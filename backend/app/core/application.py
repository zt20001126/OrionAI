"""创建 FastAPI 应用并管理 Agent 依赖的生命周期。"""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.agent import create_basic_conversation_agent
from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.infrastructure.database.checkpointer import open_checkpointer
from app.infrastructure.database.session import SessionLocal
from app.infrastructure.llm import ModelProviderError, OpenAICompatibleChatModelProvider
from app.modules.agents.image_agent.runtime.image_agent import ImageAgent
from app.modules.agents.registry import AgentRegistry
from app.modules.agents.resume_agent.runtime import ResumeAgent
from app.modules.agents.tourism_insight.runtime import TourismInsightAgent
from app.modules.auth.errors import AuthError
from app.modules.conversations.errors.errors import ConversationError
from app.modules.conversations.service.title import ModelConversationTitleGenerator
from app.modules.digital_human.agent.runtime import DigitalHumanRuntime
from app.modules.digital_human.constants import DIGITAL_HUMAN_MAX_AUDIO_BYTES
from app.modules.digital_human.middleware.upload_limit import (
    DigitalHumanAudioUploadLimitMiddleware,
)
from app.modules.digital_human.service.errors import DigitalHumanError
from app.modules.image_generation.providers.result_downloader import ImageResultDownloader
from app.modules.image_generation.providers.tokenhub_client import TokenHubImageClient
from app.modules.image_generation.service import TaskResultStore
from app.modules.membership.errors import MembershipError
from app.modules.memory_training.errors import MemoryTrainingError
from app.modules.payment.errors import PaymentError
from app.modules.reminders.errors import ReminderError
from app.modules.resume.dependencies import get_resume_photo_storage
from app.modules.resume.errors import ResumeError
from app.modules.resume.schemas import ResumeResponse, ResumeSaveRequest
from app.modules.resume.service import ResumeApplicationService
from app.modules.skills.errors import SkillsError
from app.modules.skills.repository import (
    ensure_cabin_model_tool_skill,
    ensure_digital_human_skill,
    ensure_general_chat_skill,
    ensure_image_agent_skill,
    ensure_memory_training_tool_skill,
    ensure_reminder_tool_skill,
    ensure_resume_assistant_skill,
    ensure_tourism_insight_skill,
)
from app.modules.tourism_insight.errors import TourismInsightError
from app.modules.tourism_insight.service.service import TourismInsightService
from app.modules.users.errors import UsersError

logger = logging.getLogger(__name__)


def create_agent_lifespan(
    settings: Settings,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """构建生产 Agent；Checkpointer 自有 schema 由其 setup 管理。"""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        try:
            model_provider = OpenAICompatibleChatModelProvider(settings)
            chat_model = model_provider.create_chat_model()
            title_model = model_provider.create_chat_model()
        except ModelProviderError:
            logger.exception("conversation_agent_provider_configuration_failed")
            raise
        async with open_checkpointer(settings) as checkpointer:
            with SessionLocal() as session:
                try:
                    ensure_general_chat_skill(session)
                    ensure_image_agent_skill(session)
                    ensure_resume_assistant_skill(session)
                    ensure_reminder_tool_skill(session)
                    ensure_memory_training_tool_skill(session)
                    ensure_cabin_model_tool_skill(session)
                    ensure_digital_human_skill(session)
                    ensure_tourism_insight_skill(session)
                except SQLAlchemyError:
                    session.rollback()
                    logger.exception("general_chat_skill_initialization_failed")
                    raise
            conversation_agent = create_basic_conversation_agent(
                chat_model=chat_model,
                checkpointer=checkpointer,
            )
            image_agent = ImageAgent(
                settings=settings,
                chat_model=chat_model,
                checkpointer=checkpointer,
                task_store=TaskResultStore(),
                tokenhub_client=TokenHubImageClient(settings),
                result_downloader=ImageResultDownloader(
                    timeout_seconds=settings.tokenhub_timeout_seconds,
                    max_bytes=settings.image_result_max_bytes,
                ),
            )

            def read_resume_snapshot(user_id: int):
                with SessionLocal() as session:
                    service = ResumeApplicationService(
                        session, photo_storage=get_resume_photo_storage(settings)
                    )
                    return service.read_job_snapshot(user_id)

            def apply_resume_candidate(user_id: int, candidate: dict[str, object]) -> str:
                with SessionLocal() as session:
                    service = ResumeApplicationService(
                        session, photo_storage=get_resume_photo_storage(settings)
                    )
                    return service.apply_optimization(user_id, candidate)

            def read_digital_human_resume(user_id: int) -> ResumeResponse:
                """读取数字人当前用户的完整简历；调用方：数字人简历查询工具。"""
                with SessionLocal() as session:
                    service = ResumeApplicationService(
                        session, photo_storage=get_resume_photo_storage(settings)
                    )
                    return service.get_resume(user_id)

            def save_digital_human_resume(
                user_id: int,
                payload: ResumeSaveRequest,
            ) -> ResumeResponse:
                """保存经用户确认的简历；调用方：数字人确认节点。"""
                with SessionLocal() as session:
                    service = ResumeApplicationService(
                        session, photo_storage=get_resume_photo_storage(settings)
                    )
                    return service.save_resume(user_id, payload)

            digital_human_agent = DigitalHumanRuntime(
                chat_model=chat_model,
                resume_reader=read_digital_human_resume,
                resume_writer=save_digital_human_resume,
                checkpointer=checkpointer,
            )

            resume_agent = ResumeAgent(
                chat_model=chat_model,
                checkpointer=checkpointer,
                resume_reader=read_resume_snapshot,
                resume_writer=apply_resume_candidate,
            )

            def search_tourism_rules(user_id: int, query: str) -> list[dict[str, object]]:
                with SessionLocal() as session:
                    return TourismInsightService(session).search_rules(user_id, query)

            def save_tourism_analysis(
                user_id: int,
                text: str,
                source_comment_id: str | None,
                matches: list[dict[str, object]],
            ) -> int:
                with SessionLocal() as session:
                    return TourismInsightService(session).save_analysis(
                        user_id, text, source_comment_id, matches
                    )

            tourism_insight_agent = TourismInsightAgent(
                chat_model=chat_model,
                rule_searcher=search_tourism_rules,
                result_saver=save_tourism_analysis,
                checkpointer=checkpointer,
            )
            application.state.conversation_agent = conversation_agent
            application.state.agent_registry = AgentRegistry(
                {
                    "general_chat": conversation_agent,
                    "digital_human": digital_human_agent,
                    "image_agent": image_agent,
                    "resume_assistant": resume_agent,
                    "tourism_insight": tourism_insight_agent,
                }
            )
            application.state.tourism_insight_agent = tourism_insight_agent
            application.state.conversation_title_generator = ModelConversationTitleGenerator(
                model=title_model,
                timeout_seconds=settings.conversation_title_timeout_seconds,
            )
            yield
            run_coordinator = getattr(application.state, "conversation_run_coordinator", None)
            if run_coordinator is not None:
                await run_coordinator.close()
            del application.state.conversation_agent
            del application.state.agent_registry
            del application.state.conversation_title_generator
            del application.state.tourism_insight_agent

    return lifespan


def create_app(
    *,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
) -> FastAPI:
    """创建应用；可注入测试 lifespan，生产默认启用 PostgreSQL Checkpointer。"""

    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        lifespan=lifespan or create_agent_lifespan(settings),
    )

    @application.exception_handler(AuthError)
    async def handle_auth_error(_request: Request, error: AuthError) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(ConversationError)
    async def handle_conversation_error(
        _request: Request, error: ConversationError
    ) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(DigitalHumanError)
    async def handle_digital_human_error(
        _request: Request,
        error: DigitalHumanError,
    ) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(SkillsError)
    async def handle_skills_error(_request: Request, error: SkillsError) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(UsersError)
    async def handle_users_error(_request: Request, error: UsersError) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(ResumeError)
    async def handle_resume_error(_request: Request, error: ResumeError) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(ReminderError)
    async def handle_reminder_error(_request: Request, error: ReminderError) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(MemoryTrainingError)
    async def handle_memory_training_error(
        _request: Request, error: MemoryTrainingError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=error.status_code,
            content={"detail": error.detail, "code": error.code},
        )

    @application.exception_handler(MembershipError)
    async def handle_membership_error(_request: Request, error: MembershipError) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(PaymentError)
    async def handle_payment_error(_request: Request, error: PaymentError) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    @application.exception_handler(TourismInsightError)
    async def handle_tourism_insight_error(
        _request: Request, error: TourismInsightError
    ) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})

    application.add_middleware(
        DigitalHumanAudioUploadLimitMiddleware,
        max_audio_bytes=DIGITAL_HUMAN_MAX_AUDIO_BYTES,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(api_router, prefix=settings.api_prefix)
    return application
