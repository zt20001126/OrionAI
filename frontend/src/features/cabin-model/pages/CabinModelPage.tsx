import { t } from "../../../i18n/localeStore";
import { platformPaths, type PlatformRoute } from "../../platform/platformData";
import "../cabin-model.css";

interface CabinModelPageProps {
  onNavigate: (path: PlatformRoute) => void;
}

/** 展示原始小木屋模型；输入导航回调，输出模型页面；调用方：平台路由。 */
export function CabinModelPage({ onNavigate }: CabinModelPageProps) {
  return (
    <main className="cabin-model">
      <header className="cabin-model__header">
        <h1>{t("小木屋三维模型")}</h1>
        <button
          className="button button--outline"
          onClick={() => onNavigate(platformPaths.market)}
          type="button"
        >
          {t("返回技能市场")}
        </button>
      </header>
      <iframe
        className="cabin-model__viewer"
        src="/models/cabin.html"
        title={t("小木屋三维模型")}
        sandbox="allow-scripts"
      />
    </main>
  );
}
