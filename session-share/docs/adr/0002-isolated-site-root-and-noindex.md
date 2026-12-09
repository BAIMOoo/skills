---
status: accepted
---

# 服务端 `_site/` 目录隔离与全站不可收录策略

主页静态产物在远端静态根目录下统一部署至独立子目录 `<remoteDir>/_site/`，由 Caddy 将根路径 `/` 路由至该目录，使每次主页原子替换发布与 `/<12-64位随机slug>/` 会话目录物理隔离，杜绝覆盖或误删历史分享链接的风险。同时全站（包含根路径 `/` 与所有 `/<slug>/` 分享页）维持 `robots.txt: Disallow: /` 及 `X-Robots-Tag: noindex, nofollow, noarchive`，确保站点仅面向直链与受邀访客，不向搜索引擎公开收录。
