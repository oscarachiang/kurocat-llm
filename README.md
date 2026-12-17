# KuroCat Brain

为官方桌面宠物 **KuroCat** 打造的轻量级大模型（LLM）伴侣外挂与互动引擎。

在完整保留官方 KuroCat 原生互动（抚摸、喂食、夜灯、钢琴、Coding Hooks）的基础上，本项目通过本地 MCP（Streamable HTTP）与 Hook 接口为其接入任意 **OpenAI 兼容大模型**，提供**桌面窗口与屏幕感知**、**定时与事件驱动主动陪伴**、**防重复与 BM25 长期记忆**以及**多模型热切换**能力。

---

## 核心特性

- **零依赖纯标准库核心**：基于 Python 3.10+ 标准库构建，无需复杂虚拟环境即可后台常驻运行（仅启用视觉截屏压缩时可选安装 `Pillow`）。
- **任意 OpenAI 兼容大模型 & 一键切换**：支持 OpenAI、DeepSeek、Ollama、vLLM、OneAPI / NewAPI 等任意 `/v1/chat/completions` 接口；支持通过 `profiles` 预设多套模型配置，命令行一键切换且**守护进程自动热加载**，无需重启服务。
- **事件驱动 + 定期心跳陪伴**：
  - 感知桌面活动窗口切换（支持 Hyprland / Sway / KDE Wayland / X11），并自动修复开机自启时 Wayland/Hyprland 环境变量延迟注入问题。
  - 感知鼠标摸头、挠下巴、戳鼻子、戳尾巴、拖动小猫等交互事件并实时回应。
  - 支持定期心跳问候：即使长时间停留在同一窗口，到达设定的心跳周期也会主动冒泡陪伴。
- **可选视觉感知（Vision）**：支持通过 `grim`（Wayland）或 `scrot`（X11）抓取压缩截屏，配合 `ScreenDiffTracker` 像素差异检测，画面静止时自动跳过以节省 Token。
- **防重复 & 长期记忆（SQLite + BM25）**：记录近期台词避免复读机，并从对话中自动提取主人偏好与习惯进行本地记忆检索。
- **IDE / Agent 生命周期 Hook 桥接**：提供 `antigravity_hook.py`，将编程助手的工具调用、思考、完成事件实时同步为小猫状态与气泡台词，并自动过滤多余的 JSON/动作字段。

---

## 架构概览

```text
+-----------------------+       +---------------------------+
| 桌面环境 / 交互传感器  |       |   OpenAI 兼容 LLM 接口     |
| - Hyprland/Wayland/X11|       |   (OpenAI / DeepSeek /    |
| - 抚摸/戳鼻/拖拽检测   |       |    Ollama / 本地网关等)   |
+-----------+-----------+       +-------------+-------------+
            |                                 ^
            v                                 |
+---------------------------------------------+-------------+
|                KuroCat Brain (brain.py)                   |
|  TriggerManager (防抖/心跳) + PetEngine + MemoryStore     |
+-----------------------------+-----------------------------+
                              | MCP (http://127.0.0.1:27420/mcp)
                              v
                  +-----------------------+
                  |   官方 KuroCat 桌宠    |
                  +-----------------------+
```

---

## 环境要求

1. 已安装并运行 **官方 KuroCat**（默认监听本地 MCP 端口 `27420`）。
2. **Python 3.10+**。
3. 可用的 **OpenAI 兼容 LLM 接口**（云端 API 或本地 Ollama 等）。
4. （可选，仅 Linux 视觉模式需要）`grim`（Wayland）或 `scrot`（X11），以及 `pip install -r requirements.txt`（安装 `Pillow` 用于图片压缩与差异检测）。

---

## 安装与配置流程

### 1. 克隆仓库并运行安装脚本

```bash
git clone https://github.com/oscarachiang/kurocat-llm.git
cd kurocat-llm
./install.sh
```

`install.sh` 会自动完成：
- 若不存在 `config.json`，从 `config.example.json` 复制生成；
- 生成并启用用户级 `systemd` 服务 `~/.config/systemd/user/kurocat-brain.service`。

### 2. 编辑配置文件 `config.json`

打开项目目录下的 `config.json`，填入你的接口地址、API Key 和默认模型：

```json
{
  "api_base_url": "https://api.openai.com/v1",
  "api_key": "sk-your-api-key-here",
  "model": "gpt-4o-mini",
  "profiles": {
    "openai-fast": {
      "api_base_url": "https://api.openai.com/v1",
      "api_key": "sk-your-api-key-here",
      "model": "gpt-4o-mini"
    },
    "deepseek": {
      "api_base_url": "https://api.deepseek.com/v1",
      "api_key": "sk-your-deepseek-key",
      "model": "deepseek-chat"
    },
    "local-ollama": {
      "api_base_url": "http://127.0.0.1:11434/v1",
      "api_key": "ollama",
      "model": "qwen2.5:7b"
    }
  },
  "active_profile": "",
  "kurocat_mcp_url": "http://127.0.0.1:27420/mcp",
  "cat_name": "Tom",
  "persona": "一只毒舌但很关心主人的黑色燕尾服猫，说话简短可爱、偶尔带点猫猫语气词，绝不说教。",
  "interval_minutes": 5,
  "min_trigger_seconds": 45,
  "active_window_aware": true,
  "vision_enabled": false,
  "sound_enabled": true,
  "bubble_ttl_ms": 12000,
  "break_remind_minutes": 60
}
```

#### 配置字段说明

| 字段 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `api_base_url` | `https://api.openai.com/v1` | OpenAI 兼容接口 Base URL |
| `api_key` | *(必填)* | 对应的 API Key（本地 Ollama 可填任意非空字符串） |
| `model` | `gpt-4o-mini` | 当前使用的模型 ID |
| `profiles` | `{...}` | 多模型/多服务商预设集合，配合 `active_profile` 一键切换 |
| `active_profile` | `""` | 当前激活的预设名称；留空则使用顶层 `api_base_url` / `model` |
| `kurocat_mcp_url` | `http://127.0.0.1:27420/mcp` | 官方 KuroCat MCP 地址 |
| `cat_name` | `Tom` | 气泡角标显示的小猫名字 |
| `persona` | *(见示例)* | 小猫人设与说话风格 |
| `interval_minutes` | `5` | 定期心跳问候周期（分钟，带 ±15% 随机抖动） |
| `min_trigger_seconds` | `45` | 两次主动冒泡之间的最短冷却时间（秒） |
| `active_window_aware` | `true` | 是否感知当前活动窗口应用与标题 |
| `vision_enabled` | `false` | 是否在后台心跳附带压缩截屏 |
| `sound_enabled` | `true` | 冒泡时是否触发官方 KuroCat 音效 |
| `bubble_ttl_ms` | `12000` | 气泡停留时长（毫秒） |

> 也支持环境变量覆盖：`KUROCAT_LLM_BASE_URL`、`KUROCAT_LLM_API_KEY`、`KUROCAT_LLM_MODEL`、`KUROCAT_LLM_PROFILE`、`KUROCAT_MCP_URL`。

---

## 切换大模型

支持**预设配置切换**、**持久化切换模型**以及**单次临时指定模型**，且正在运行的 `kurocat-brain.service` 会在 5 秒内自动热加载生效：

```bash
# 查看已配置的 profiles 与接口支持的模型列表
python3 brain.py --list-models

# 切换到预设 profile（如 deepseek / local-ollama），自动写入 config.json 并热生效
python3 brain.py --use-profile deepseek

# 直接切换当前接口下的模型 ID，自动写入 config.json 并热生效
python3 brain.py --set-model gpt-4o

# 仅本次运行临时使用指定模型或预设（不修改 config.json）
python3 brain.py --once --model deepseek-chat
python3 brain.py --chat "帮我看看这段代码" --profile local-ollama
```

---

## 多客户端接入（OpenCode / DeepSeek Harness / Antigravity / Claude Code / Codex）

除了后台桌面伴侣守护进程外，本项目还为常见 AI 编程客户端提供原生插件或 Hook 桥接，均会自动读取 `config.json`（支持 `--set-model` / `--use-profile` 热切换模型）与 `live_lines.json`：

- **OpenCode（1.x & 2.x）**：
  将 `plugins/opencode/kurocat.js` 复制到 `~/.config/opencode/plugins/kurocat.js` 并重启 OpenCode。
  ```bash
  mkdir -p ~/.config/opencode/plugins
  cp plugins/opencode/kurocat.js ~/.config/opencode/plugins/kurocat.js
  ```
- **DeepSeek Harness（Cordis 插件）**：
  将 `plugins/deepseek-harness/index.js` 覆盖到你的 DeepSeek Harness `dsh-kurocat` 插件目录（例如 `~/.dsh/profiles/desktop/node_modules/dsh-kurocat/index.js`）。
- **Antigravity / Claude Code / Codex / Gemini CLI**：
  在对应客户端的 Hook 配置中将 `SessionStart`、`PreToolUse`、`PostToolUse`、`Stop`、`SessionEnd` 指向：
  ```bash
  python3 /path/to/kurocat-llm/antigravity_hook.py --client "Claude Code"
  ```
  （通过 `--client` 指定客户端显示名称，默认 `Antigravity`；也可用 `KUROCAT_BRAIN_DIR` 环境变量指定配置目录）。

---

## 日常使用与服务管理

### 手动命令

```bash
# 立即让小猫根据当前窗口与时间说一句
python3 brain.py --once

# 让小猫截屏看一眼当前屏幕再吐槽/鼓励你
python3 brain.py --once --vision

# 在终端和猫猫聊一句（会记住重要事实并弹出气泡）
python3 brain.py --chat "今天写代码有点累"
```

### Systemd 后台服务管理

```bash
# 查看运行状态
systemctl --user status kurocat-brain.service

# 查看实时日志
journalctl --user -u kurocat-brain.service -f

# 重启服务
systemctl --user restart kurocat-brain.service

# 停止 / 禁用开机自启
systemctl --user stop kurocat-brain.service
systemctl --user disable kurocat-brain.service
```

---

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```

---

## 常见问题排查

1. **开机后小猫长时间不说话**
   - 检查 `systemctl --user status kurocat-brain.service` 与 `journalctl --user -u kurocat-brain.service -n 50` 确认服务正常且官方 KuroCat 的 `27420` 端口已开启。
   - 本项目已内置 Hyprland/Wayland 运行时 socket 自动发现逻辑，并修复了同一窗口停留期间心跳被永久跳过的问题。
2. **气泡里偶尔出现奇怪的英文键值**
   - `llm_client.py` 与 `antigravity_hook.py` 已内置 JSON 与单引号字典解析兜底，会自动提取纯文本台词，避免原始结构化内容直接显示在桌宠气泡中。

---

## 许可证

[MIT](LICENSE)
