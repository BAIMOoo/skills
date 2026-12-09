---
status: accepted
---

# 主页生成器内置于 Skill 仓库，个人站点数据仅存本地配置

主页渲染与发布能力（`publish-home`）直接维护在 `session-share` Skill 仓库内，与会话分享页共享同一套 Mira/Pixel 样式 Token 与点阵字体子集化逻辑，避免另起仓库导致视觉漂移或额外维护负担。与此同时，站长个人域名、服务器连接与精选公开示例清单严格存放在本机 `~/.orca/session-share.json`，绝不写入公开代码库，确保公开发布零泄密且所有用户均可一键为自有域名生成同款主页。
