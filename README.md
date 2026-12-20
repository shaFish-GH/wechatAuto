# WeChatAuto4

Windows 微信自动回复/接单工具。支持读取本机微信数据库增量消息、按群和回复目标匹配规则、发送文字或 MiniMax 克隆音色语音条，以及主设置/分身两套配置切换。

## 功能

- 本机微信数据库增量读取，支持本机数据目录与密钥缓存；只读加密库，不生成或导出明文数据库。
- 「扫描微信」自动搜索本机固定磁盘、各 Windows 用户目录和常见 `xwechat_files` / `WeChat Files` 路径，不需要预先知道数据地址。
- 规则：关键词后缀、关键词固定/提取回复、区间回复、计算回复、AI 回复。
- 语音：MiniMax TTS 流式合成、整句缓存、最近语音码后台预生成；VB-Cable 虚拟声卡发送微信原生语音条。
- 群回复目标、群昵称、白名单/黑名单、抢单次数、打开独立聊天窗口。
- 监听群列表支持 Ctrl/Shift 多选；只有高亮的群会被监听；「清空选中」只删除高亮群，规则归档保留。
- 主设置 / 分身两套配置，可在界面中切换。

## 环境

- Windows 10/11，微信 PC 版已登录。
- Python 3.12（当前开发环境）。
- VB-Cable 虚拟声卡（语音条发送需要）。
- MiniMax API Key 与复刻音色 ID（使用 MiniMax 语音时需要）。

```powershell
python -m pip install -r requirements.txt
# 开发/打包环境
python -m pip install -r requirements-dev.txt
```

`pywxauto` 当前使用 1.1.1。如果 PyPI 无法安装，请从其项目仓库安装对应版本：
<https://github.com/miloira/pywxauto>。

## 配置与运行

1. 复制配置示例：

   ```powershell
   copy WeChatAuto4.config.example.json WeChatAuto4.config.json
   ```

2. 启动：

   - 推荐双击 `启动.bat`：有打包好的 EXE 时优先启动 EXE；
   - 或者用已安装依赖的虚拟环境运行：

   ```powershell
   python WeChatAuto4.py
   ```

   注意：源码方式必须使用装好 `requirements.txt` 的 Python 环境；系统 Python 如果没装 `sqlcipher3`，会报“缺少 sqlcipher3 依赖”。

3. 在界面中：
   - 「账号与数据源」连接微信数据库；
   - 填写 MiniMax API Key / 音色 ID（或使用示例占位符替换为你自己的值）；
   - 添加监听的群聊/私聊，配置回复目标和规则；
   - 连接当前登录的微信，开始监控。

语音设置中的「按住录音」可调整：

- `early_record`：请求发出后提前按住录音，用来隐藏 TTS 首音等待；
- `min_hold_seconds`：微信语音条最短按住时间，默认 2.2 秒，设置里最低可调到 1.5 秒。

## 构建 EXE

在仓库根目录执行：

```powershell
pyinstaller 微信自动回复4.spec --noconfirm
```

输出在 `dist/微信自动回复4/`。`dist/`、`build/`、`voice_cache/`、`wechat_data/` 和真实配置文件都不应提交。

### 单文件 EXE

```powershell
pyinstaller 微信自动回复4-单文件.spec --noconfirm
```

输出为 `dist_single/微信自动回复4-单文件.exe`，不需要旁边的 `_internal` 文件夹。

单文件模式每次启动会先把运行库解压到系统临时目录，所以启动会比文件夹版稍慢；配置、`voice_cache`、`wechat_data` 仍然放在 EXE 所在目录旁边，不要放在只读目录或压缩包里运行。别人使用时仍需准备自己的微信账号、数据库密钥、MiniMax Key/音色、VB-Cable 和 ffmpeg。

## 安全与隐私

- 不要提交真实 `WeChatAuto4.config.json`，其中可能包含 MiniMax API Key、微信 wxid、群名等。
- 不要提交 `wechat_data/`、`voice_cache/`、`*.keys.json`、授权文件、日志或语音样本。
- 仓库只保留 `WeChatAuto4.config.example.json` 作为脱敏模板。
- 微信数据库密钥和本机数据库数据属于敏感信息，请只在本地保存。

## 目录结构

```text
WeChatAuto4.py                 主程序和界面
wechat_local_db.py             微信本机数据库增量读取
wechat-voice-bot/voice_sender.py  VB-Cable 录音/发送语音条
微信自动回复4.spec             PyInstaller 文件夹版配置
微信自动回复4-单文件.spec      PyInstaller 单文件配置
WeChatAuto4-需求文档.md        功能需求
本机微信数据说明.md            本机数据库/密钥说明
WeChatAuto4.config.example.json 脱敏配置示例
requirements*.txt              依赖
```

## 已知限制

- 内存取钥已适配微信 **4.2.0.13**（`Config.Cipher` 方式）；4.2.1.53 等更新小版本未验证。已有缓存的账号可继续使用 `all_keys.json`，4.1.9 可能因版本过低无法登录，详见 `本机微信数据说明.md`。
- 微信 PC 版界面自动化受版本影响；语音发送需要聊天窗口可操作且输入框能获得焦点。
- 语音条受微信录音时长和上传机制限制，不能像文字一样瞬间完成。
