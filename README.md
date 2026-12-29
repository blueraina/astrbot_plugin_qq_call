# QQ 语音通话

让 AstrBot 接听指定好友的 QQ 语音电话，或按指令加入已有的群语音。机器人沿用当前会话的人格，支持随时打断、边打字边聊和逐字朗读。每个群聊和私聊都可以单独选音色。

> 从 v1.0.2 升级时，请先看[迁移说明](docs/deployment.md#从-v102-迁移)。v1.1.0 使用新的插件 ID 和通话桥路径，单独更换 ZIP 不会迁移已有设置。

## 使用

| 操作 | 指令或方式 |
| --- | --- |
| 好友通话 | 用绑定账号拨打 QQ 语音电话 |
| 群语音 | 群内发起语音后，由绑定用户发送 `/电话 加入` |
| 通话状态 | `/电话 状态` |
| 选择音色 | `/语音 列表` 查看编号，`/电话 音色 3` 只修改当前聊天的电话音色 |
| 恢复音色 | `/电话 音色 默认` 恢复跟随当前聊天的语音配置 |
| 文字对话 | 在通话对应的聊天里打字，机器人通过电话回应 |
| 逐字朗读 | `/电话 读 你好`，或用 `/电话 朗读 开` 和 `/电话 朗读 关` 切换 |
| 退出 | `/电话 挂断` 或 `/电话 退出` |

每次只能接通一场通话。群语音接收的是参与者混音，插件不会根据声音识别发言人。群通话前请先告知参与者将使用云端语音识别。文字只接收绑定用户在对应聊天里发送的内容，私聊文字不会转进群通话。

## 开发

| 路径 | 内容 |
| --- | --- |
| [astrbot_plugin_qq_call](astrbot_plugin_qq_call/) | AstrBot 命令、接听策略、语音检测、流式对话与播放 |
| [bridge](bridge/) | 为 Linux QQ 适配的 NapCat 通话桥和媒体进程源码 |
| [deploy](deploy/) | Linux 部署参考文件，需要按实际环境检查路径与依赖 |
| [tests](tests/) | 权限、打断、音色回退、音频检查和故障测试 |
| [docs/voice.md](docs/voice.md) | 超时设置、备用音色和音频异常检查 |

建议使用 Python 3.12。仅构建安装包需要 Python 标准库。在仓库根目录执行以下命令。

```bash
python3 tools/package.py
```

生成的 `dist/astrbot_plugin_qq_call.zip` 可上传到 AstrBot。不要把整个仓库的源码压缩包当成单个插件安装。该包不含 QQ 客户端、服务端凭据和通话桥运行环境。

### 测试

在已安装 NumPy、httpx 和 AstrBot 的 Python 3.12 开发环境中执行以下命令。通话桥的本地测试还需要 Node.js 22 和 Bash。

```bash
python3 -m unittest discover -s tests -v
bash bridge/tests/run-local.sh
```

上面的桥接测试使用模拟账号和本地回调。声卡测试只在独立测试总线下执行。真实双向通话需要另行验证。提交到此仓库不会自动重载线上服务。

## 运行条件

- 已测试的组合包括 AstrBot 4.27.4、aiocqhttp、NapCat 4.18.8 和独立的 Linux x64 QQ 3.2.34-53644 媒体进程。
- 依赖已有的 `astrbot_plugin_voice_reply` 和 `astrbot_plugin_mathsolve` 音色目录。需要在 AstrBot 中启用识别、对话和配音提供商，并在本插件里填写对应 ID。配置文件提供的 ID 是示例，迁移时应按环境修改。
- `accounts.json` 和 `control.token` 由部署方保管。未配置账号时插件保持关闭。仓库不包含账号、密钥、通话录音或本地数据库。
- 音频由独立 PulseAudio 总线传递。详见[部署与诊断](docs/deployment.md)。

## 来源

通话桥适配自 [KoishiRTC](https://github.com/Touch-Night/KoishiRTC/tree/main/bridge/qq) 0.2.1 和 [maibot-qq-voice-call](https://github.com/ClaudiaGardner/maibot-qq-voice-call)。桥接代码保留 [GPL-3.0-only 许可](bridge/LICENSE)、[来源说明](bridge/ATTRIBUTION.md) 和[第三方声明](bridge/THIRD_PARTY_NOTICES.md)。
