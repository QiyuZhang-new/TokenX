# TokenX v0.5 GitHub Pages 上线与复核手册

> **安全与范围声明**：本工作流（[`.github/workflows/pages.yml`](../.github/workflows/pages.yml)）默认采用手动触发（`workflow_dispatch`），构建（`build`）、测试（`test`）与部署（`deploy`）三个任务严格隔离，`pages: write` / `id-token: write` 权限仅授予 `deploy` 任务，且**只上传白名单目录 `site/`**（绝不将仓库源码、`docs/`、私有问卷答卷、工作区日志或 SQLite 数据库打包进静态站点）。
> **当前状态**：本轮尚未执行远程推送或 Pages 部署，因此 `README.md` 首屏**不会**将候选线上链接宣称为已可访问。

---

## 一、首次启用 GitHub Pages 的最短步骤（由仓库维护者手动执行）

1. 检查现有配置：打开仓库 `Settings → Pages`，确认此前是否已有旧版 Pages 部署或自定义域名（避免无意覆盖）。
2. 将 `Build and deployment → Source` 设置为 **`GitHub Actions`**（参考 [GitHub 官方自定义工作流文档](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)）。
3. 推送包含 v0.5 修改的分支后，进入仓库 `Actions → Build, Test, and Deploy TokenX v0.5 Static Site to GitHub Pages`，点击 **`Run workflow`** 手动触发一次构建、浏览器测试与部署。
4. 等待 `build → test → deploy` 全部变绿后，在 `deploy` 任务输出中记录实际分配的项目地址（通常为 `https://<owner>.github.io/TokenX/`）。

---

## 二、上线后必做复核清单

上线后请在桌面端与手机端浏览器逐项核对：

1. **项目子路径与静态资源**：访问 `https://<owner>.github.io/TokenX/` 与 `https://<owner>.github.io/TokenX/survey.html`，打开开发者工具 Network 面板确认 `styles.css`、`app.js`、`survey.js`、`data/bundle.json` 全部返回 `200`，零 `404`、零外网 CDN 请求、零控制台报错。
2. **刷新与 Hash 路由**：切至 `#calculator` 与 `#research` 后执行浏览器硬刷新（`Ctrl+Shift+R`），确认页面停留在对应板块且无 404。
3. **核心交互复验**：在首屏点击「晚 1 秒（17:50:00 → 17:50:01）」「确认下单并冻结」「推进至 D+1 秒触发超时退款」「重置本场景」，以及商业面板调费率至 `301 bps` 观察 `M` 反超 `R`。
4. **更新 README 线上入口**：确认线上站点完全正常后，再手动把实际可访问的 Pages URL 补充到根 `README.md` 的首屏体验入口中（上线前保持以离线双击 HTML `offline/tokenx_v05_offline.html` 为主入口）。
