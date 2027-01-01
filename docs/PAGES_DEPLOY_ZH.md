# TokenX v0.5.2 GitHub Pages 上线与复核手册

> **安全与范围声明**：本工作流（[`.github/workflows/pages.yml`](../.github/workflows/pages.yml)）默认采用手动触发（`workflow_dispatch`），构建（`build`）、测试（`test`）与部署（`deploy`）三个任务严格隔离：
> - `build` 仅从仓库已跟踪的 `evidence_v05/public/` 与 `web/v05_src/` 构建到干净的 `site_stage/` 并通过 `include-hidden-files: true` 保留 `.nojekyll`，写入 `<meta name="tokenx-build">` 版本标记；
> - `test` 使用 Ubuntu 24.04，适配锁定的 Playwright 1.52。先删除 checkout 中的旧 `site/` 再下载同一份 `tokenx-v05-site-stage` 产物，通过项目固定锁文件（`package.json` + `package-lock.json`）执行 `npm ci`、`npx playwright install --with-deps chromium`、纯函数单测与真实 Chromium 端到端测试（含 6,012 点前端逐点对账，不依赖 `NODE_PATH`）；
> - `deploy` 独占 `pages: write` / `id-token: write` 权限，仅上传经验证的白名单静态目录（绝不带入 `.db`、问卷答卷、测试夹具、日志或源码树）。
> - **已发布 [v0.5.2 在线演示](https://qiyuzhang-new.github.io/TokenX/)**。[第 3 次工作流](https://github.com/QiyuZhang-new/TokenX/actions/runs/53173478295) 通过构建、浏览器测试和部署。托管内容对应 [`e253d97f`](https://github.com/QiyuZhang-new/TokenX/commit/e253d97f90b8a3b79bedc8a7b53de516c7f46a8b)，构建标识为 `v0.5.2-a2d3e3f1ee83`。
> - 2027 年 1 月 2 日（北京时间）使用 Edge 访问公开站点，验证换单、退款、到期试算和慢交割反例。`docs/pages_deployment.json` 记录发布地址和对应构建，离线复核仅检查链接和构建是否相符。

---

## 一、首次启用 GitHub Pages 的最短步骤（手动执行）

1. 检查仓库 `Settings → Pages`，确认无冲突的旧部署，将 `Build and deployment → Source` 设为 **`GitHub Actions`**（参考 [GitHub 官方自定义工作流文档](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)）。
2. 审阅本地改动并自行 `git commit` / `git push` 后，进入 `Actions → Build, Test, and Deploy TokenX Static Site to GitHub Pages`，点击 **`Run workflow`** 手动触发。
3. 等待 `build → test → deploy` 全部变绿后，记下 `deploy` 任务输出的线上 URL（通常为 `https://qiyuzhang-new.github.io/TokenX/`）。

---

## 二、上线后一键自动化复核命令

> - **已发布 [v0.5.2 在线演示](https://qiyuzhang-new.github.io/TokenX/)**。[第 3 次工作流](https://github.com/QiyuZhang-new/TokenX/actions/runs/53173478295) 通过构建、浏览器测试和部署。托管内容对应 [`e253d97f`](https://github.com/QiyuZhang-new/TokenX/commit/e253d97f90b8a3b79bedc8a7b53de516c7f46a8b)，构建标识为 `v0.5.2-a2d3e3f1ee83`。
> - 2027 年 1 月 2 日（北京时间）使用 Edge 访问公开站点，验证换单、退款、到期试算和慢交割反例。`docs/pages_deployment.json` 记录发布地址和对应构建，离线复核仅检查链接和构建是否相符。

```bash
make check-live-pages LIVE_URL=https://qiyuzhang-new.github.io/TokenX/
# 或直接调用：
PYTHONPATH=src python3 scripts/verify_v05.py --check-live-url https://qiyuzhang-new.github.io/TokenX/
```

验收通过后，再手动把已核实的线上链接写入根 `README.md` 首屏，并可用 `PYTHONPATH=src python3 scripts/verify_v05.py --verified-live-url https://qiyuzhang-new.github.io/TokenX/` 确认文档链接一致。
