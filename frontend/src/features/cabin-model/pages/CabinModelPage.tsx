import { t } from "../../../i18n/localeStore";
import "../cabin-model.css";

/** 展示小木屋模型；无输入，输出模型展示页面；调用方：平台路由。 */
export function CabinModelPage() {
  return (
    <section className="cabin-model" aria-label={t("小木屋三维模型")}>
      <header className="cabin-model__header">
        <h1>{t("小木屋三维模型")}</h1>
      </header>
      <iframe
        className="cabin-model__viewer"
        src="/models/cabin.html"
        title={t("小木屋三维模型")}
        sandbox="allow-scripts"
      />
    </section>
  );
}
