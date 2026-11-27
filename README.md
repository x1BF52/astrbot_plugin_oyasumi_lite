# 作息小助手 Lite (`astrbot_plugin_oyasumi_lite`)

基于 [astrbot_plugin_oyasumi](https://github.com/RichardLiuda/astrbot_plugin_oyasumi) 精简与重构的 AstrBot 早安/晚安作息追踪插件。

## 主要优化

- **彻底修复时区问题**：内置 `TimeProvider`，默认 `timezone="auto"` 自动读取 AstrBot 全局时区配置（如 `Asia/Shanghai`），也可手动指定 IANA 时区或 `UTC+8` 偏移；全链路（事件记录、统计区间、SQLite 写入时间戳）均不再依赖容器/系统默认 UTC 时区。
- **去除冗余 WebUI**：移除 `quart` / `hypercorn` 独立 Web 服务器、前端静态资源和定时快照，依赖更轻、启动更快、零端口占用。
- **更干净的回复与功能**：
  - 模板回复新增 `{sleep_time_short}` / `{wake_time_short}`（如 `03-01 23:30`），移除硬编码的额外后缀干扰。
  - 新增 `/作息 删除 <session_id>` 命令，方便清理误触发记录。
  - `/作息 状态` 直接展示当前生效时区与插件时间，排查一目了然。
  - 保留核心 LLM Tools（`oyasumi_sleep_stats`、`oyasumi_sleep_analysis`）与会话人格融合。

## 命令一览

| 命令 | 说明 |
| --- | --- |
| `/作息` | 查看命令帮助（别名 `/sleep`、`/oyasumi`） |
| `/作息 状态` | 查看插件状态、生效时区与当前时间 |
| `/作息 看板 [天数]` | 查看最近 N 天作息趋势（默认 7 天） |
| `/作息 统计 [开始日期] [结束日期] [用户ID]` | 查询睡眠统计摘要 |
| `/作息 分析 [开始日期] [结束日期] [用户ID]` | 调用大模型生成个性化作息分析 |
| `/作息 会话 [条数] [用户ID]` | 查看最近睡眠会话列表 |
| `/作息 修正 <会话ID> [入睡时间] [醒来时间]` | 手动修正会话时间（用 `-` 保留原值） |
| `/作息 删除 <会话ID>` | 删除指定会话记录 |

## 安装方式

在 AstrBot WebUI 的 **插件管理 -> 安装插件** 中填入本仓库地址即可安装，或直接克隆到 AstrBot 的 `data/plugins/` 目录下并重启。
