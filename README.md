# astrbot_plugin_alive

一个让机器人更像“活人”的 AstrBot 插件，包含以下能力：

- 偶尔打错字并自动纠正
- 在合适的时机撤回消息，并在撤回后做一些自然的后续反应
- 根据内容自动补上 emoji 或颜文字
- 心血来潮主动戳人
- 被戳时做出回应
- 有概率引用用户消息进行回复

## 安装

在 AstrBot 面板中使用 GitHub 地址安装：

https://github.com/anrrow2002-ctrl/astrbot_plugin_alive

## 配置

插件会读取 `_conf_schema.json` 中的配置项，默认值已经适合直接使用。

- `typo_enabled`
- `typo_prob`
- `regret_enabled`
- `regret_mode`
- `regret_prob`
- `emoji_enabled`
- `emoji_prob`
- `kaomoji_enabled`
- `kaomoji_prob`
- `poke_enabled`
- `poke_prob`
- `poke_react`
- `quote_enabled`
- `quote_prob`

## 注意事项

- 已移除消息停顿和分段发送，回复改为交由 AstrBot / QQBot 原生发送逻辑处理。

- 仅支持 `aiocqhttp` 平台。
- 被戳反应需要 `aiocqhttp` 透传 notice 事件。
- 概率配置可调，默认值可直接使用。
