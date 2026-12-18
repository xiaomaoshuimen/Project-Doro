# Doro

Doro 是一个可以聊天、记录相处时间和保存记忆的桌面伙伴。

## 怎么运行

在 PyCharm 里打开这个文件夹，选择项目的 `.venv` 解释器。运行 `pet.py` 打开桌宠，运行 `main.py` 在终端聊天。两个入口共用同一份记录。重复打开桌宠会找回聊天窗，跨入口启动时会提示你先退出原来的程序。

新环境可以在项目根目录用 `uv sync --locked` 安装依赖。将自己的 `DEEPSEEK_API_KEY` 放在根目录的 `.env` 里。没有密钥时仍可查看时间、管理记忆和使用本地指令。

## 调整 Doro 的设置

右键 Doro 或托盘图标，选择「设置」。每次只修改一项。返回、按 Esc 或点「取消」均会撤销这次预览。

| 页面 | 能做什么 | 保存后 |
| --- | --- | --- |
| [聊天背景](ui/settings/background.py) | 选择本地图片，调透明度、模糊，或恢复默认 | 聊天窗立即更新，原图可移走 |
| [形象大小](ui/settings/appearance.py) | 在 50% 到 150% 之间实时预览当前形象 | 记住大小和位置，默认 100% |
| [聊天记录](ui/settings/history.py) | 查看文件位置和大小，打开文件夹，选择其他目录或恢复默认 | 确认后复制所有会话，再切换读写位置，保留旧文件 |

聊天和主动问候共用「活泼调皮」这一种初始性格，旧风格偏好不再生效。说话方式会参考已有对话和可用的记忆。当前还没有独立的性格成长记录。

「主动聊天」保留在右键菜单，默认关闭，开启时会说明数据和费用。模型、时间和主动聊天的参数继续读取 `data/config.json`。输入「查看设置」可在本机查看运行参数。手动编辑配置前建议先退出程序。密钥只放在 `.env`。

## 遇到问题时

在桌宠或终端输入「运行诊断」，也可以右键 Doro → 运行诊断。只复制诊断摘要就能看到最近一次错误的类型和项目内的位置。日志默认保存在 `data/logs/`，不随代码提交。

- 如果启动时无法建立模型客户端，Doro 仍可处理本地指令。修好配置后输入「重新连接」，再发送一条新消息。
- 遇到 401 时请检查密钥，遇到 402 时请检查余额。两种情况都会暂停模型请求，直至你输入「重新连接」或重启。
- 网络请求重试耗尽后进入本地模式。恢复检查只尝试建立到模型服务地址的 TLS 连接。连接恢复并不代表账号、余额或模型一定可用。不会把失败的消息重新发给模型。

更多细节见[桌宠诊断与恢复](docs/桌宠使用说明.md#运行诊断与恢复)。

## 想改什么，去哪里找

| 想了解的功能 | 从这里开始 |
| --- | --- |
| 默认值、范围、读取与保存设置 | [统一配置](services/config.py) 和 [设置窗口和页面列表](ui/settings/window.py) |
| 收到一句话后会发生什么 | [聊天流程](core/chat.py) → [本地指令](core/commands.py) 或 [模型调用](core/model.py) |
| 运行日志和断网恢复 | [诊断](services/diagnostics.py) 和 [模型连接](core/model.py) |
| Doro 什么时候主动聊天 | [主动聊天判断](core/initiative.py) |
| 名字、生日和相处风格 | [身份](character/identity.py) 和 [性格](character/personality.py) |
| 对话、记忆和发给模型的内容 | [对话](memory/conversations.py)、[长期记忆](memory/long_term.py)、[提示内容](memory/prompt.py) |
| 联网校时和聊天时长 | [时钟](time_system/network_clock.py)、[计时](time_system/session.py)、[时间问答](time_system/time_chat.py) |
| 桌宠、聊天窗和诊断窗口 | [桌宠](ui/desktop.py)、[聊天窗](ui/pet_ui.py)、[诊断和人格档案](ui/personality_ui.py) |
| 费用和数据路径 | [价格](services/pricing.py)、[用量](services/billing.py)、[读写路径](services/storage.py) |
| 桌宠的图标和图片 | [assets](assets/) |
| 自动测试和以前的练习 | [tests](tests/) 和 [手动示例](tests/examples/) |

## 两个入口怎样协作

1. [命令行](main.py) 和 [桌宠](pet.py) 启动新会话前，会通过 [data_session](services/storage.py) 申请使用同一份数据。若已有程序在使用，后启动的入口给出提示并退出，模型和后台任务都不会启动。
2. 启动成功后，两个入口共用 [聊天流程](core/chat.py)。[本地指令](core/commands.py) 直接处理查看时间、管理记忆等请求，普通消息交给 [模型](core/model.py)。
3. 退出时释放数据锁。若进程意外结束，系统也会释放锁。看到空文件 `data/.doro.lock` 属于正常现象，无需删除。

## 本地数据

- `data/` 由程序按需创建。`history.json` 默认在这里保存对话，换位置时由[记录存储模块](services/history_store.py)复制并校验，`memories.json` 保存长期记忆，其他文件保存时间、费用、背景副本和桌宠设置。默认位置见 [services/storage.py](services/storage.py)。
- 旧版的聊天文本和测试数据也放在 `data/` 里。旧设计稿、项目对话记录和早期压缩包保存在本机的 `docs/archive/`。
- `.env`、`data/` 和 `docs/archive/` 已加入 Git 忽略规则。分享代码时保留这些文件在本地，并另行核对素材授权和提交历史。

## 测试

在根目录运行下面的命令。自动测试使用模拟回复和临时记录。手动示例不参与测试，单独运行 `tests/examples/api_demo.py` 会调用模型并消耗额度。

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

## 使用说明

[桌宠](docs/桌宠使用说明.md) · [聊天记录](docs/聊天记录管理说明.md) · [长期记忆](docs/长期记忆说明.md) · [时间感知](docs/时间感知说明.md) · [费用](docs/费用统计说明.md)
