<div align="center">

<img src="./assets/logo.png" alt="Rex-AED Logo" width="112" />

<h1>Rex-AED</h1>

<p>
  <strong>
    面向 <a href="https://www.superlogical.com/rex">Rex</a> 终端服务的灾备与复苏工具（Automated External Defibrillator）——自动拍摄防覆盖定时快照，在 Rex 服务重启或意外关闭后一键恢复所有会话、标签页、分屏/悬浮布局、工作目录及运行中的工具（<code>agy</code>、<code>Codex</code>、<code>LazyVim</code>、<code>pnpm</code>、<code>SSH</code>）。
  </strong>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-%3E%3D3.9%20stdlib-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python >=3.9 stdlib" />
  <img src="https://img.shields.io/badge/Rex-CLI-8B5CF6?style=flat-square" alt="Rex CLI" />
  <img src="https://img.shields.io/badge/Platform-macOS%20launchd-334155?style=flat-square&logo=apple&logoColor=white" alt="Platform macOS launchd" />
  <img src="https://img.shields.io/badge/Agent%20Skill-npx%20skills-16A34A?style=flat-square" alt="Agent Skill" />
</p>

<p>
  <a href="./README.md">English</a> · <strong>简体中文</strong>
</p>

</div>

---

## 为什么需要 Rex-AED？

当 **[Rex](https://www.superlogical.com/rex)** 服务重启、崩溃或意外退出时，多会话工作区里的分屏比例、悬浮层、正在协作的 AI 编程 Agent、编辑器和开发服务器往往会退回空白 `zsh` 甚至全部清空。

**Rex-AED** 通过定时去重快照 + **三层防覆盖保护机制**，确保重启后的空壳终端绝不会冲掉你最后一份健康工作区。意外发生时，一条命令即可精准“除颤复苏”。

## 核心特性

- **全量状态快照**：完整记录所有 Session、Tab、平铺分屏树与比例、悬浮层、Pane 标签、工作目录、活跃进程、监听端口及恢复命令，同时输出机器可读 `latest.json` 与人/AI 易读 `latest.md`。
- **三层防覆盖保护**：自动拦截重启后的空 shell 覆盖基线，并在实例变更时自动冻结永久重启前归档。
- **原地恢复 & 全量重建**：
  - `--into-existing`：精确匹配现有会话/标签页，**仅向空闲 pane 下发恢复命令**（繁忙 pane 自动跳过）。
  - 全量重建模式：Rex 完全为空时自动重建全部会话、分屏树、悬浮层、焦点与程序。
  - 支持 `--dry-run` 安全预览，确认无误再执行。
- **一键体检 & macOS `launchd` 定时任务**：内置 `doctor` 诊断命令与零依赖 `launchd` 定时器（默认每 5 分钟快照一次，安装即刻拍下首张基线）。
- **原生 Agent Skill**：既可命令行独立运行，也可作为 AI Agent Skill（[SKILL.md](./SKILL.md)）使用，内置首次配置引导、定时任务自检与恢复后校验流程。

## 安装

### 通过 `skills` CLI 安装（推荐）

```bash
npx skills add horseson2018/rex-aed
```

### 手动克隆

```bash
git clone https://github.com/horseson2018/rex-aed.git ~/.agents/skills/rex-aed
```

> **依赖要求**：已安装 `rex` CLI、Python 3.9+（纯标准库，零第三方依赖）；自动定时备份需 macOS `launchd`（快照与恢复脚本本身支持手动或 cron 调用）。

## 快速开始

安装后建议立即启用定时快照（或直接对 AI Agent 说「帮我配置 rex-aed 定时备份」），确保崩溃前已有可用基线：

```bash
# 1. 安装 5 分钟定时快照（RunAtLoad=true，安装后立即拍摄首张快照）
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh install --interval 300

# 2. 运行一键体检并查看可用快照
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh doctor
~/.agents/skills/rex-aed/scripts/rex-restore.py --list

# 3. Rex 重启后先预览原地恢复计划
~/.agents/skills/rex-aed/scripts/rex-restore.py --into-existing --resume-mode safe --dry-run

# 4. 执行原地恢复（如需一并启动 pnpm dev 与 ssh，改用 --resume-mode all）
~/.agents/skills/rex-aed/scripts/rex-restore.py --into-existing --resume-mode safe
```

如果 Rex 启动后完全空白（0 个会话），去掉 `--into-existing` 即可全量重建布局并恢复程序：

```bash
~/.agents/skills/rex-aed/scripts/rex-restore.py --resume-mode safe --dry-run
~/.agents/skills/rex-aed/scripts/rex-restore.py --resume-mode safe
```

## 三层防覆盖保护机制

所有快照默认保存在 `~/.local/state/rex/snapshots/`：

| 路径 | 作用 |
| --- | --- |
| `latest.json` / `latest.md` | **受保护的**默认恢复基线（JSON 数据 + Markdown 概览） |
| `latest-live.json` | 仅当防覆盖保护生效时写入的实时视图，不污染 `latest.json` |
| `pre-restart/` | 每次检测到 `server.instance_id` 变化时自动冻结的重启前归档（默认保留最近 30 份，`--keep-pre-restart 0` 可关闭清理） |
| `history/` | 去重后的时间戳历史快照（默认保留最近 96 份） |
| `launchd.log` | 定时任务运行日志 |

`rex-snapshot.py` 内置三道防线：

1. **零活跃程序拦截**：当 `latest.json` 有活跃程序（`> 0`）而当前服务全是空闲 shell（`0`）时，拒绝覆盖 `latest.json`，改为写入 `latest-live.json`。*（保守设计说明：即使 Rex 未重启，如果你下班时手动关完了所有程序，基线也会保持冻结；若想同步空基线，收工前跑一次 `rex-snapshot.py --force` 即可，或者等下次新开程序后自动解锁。）*
2. **重启后回退保护**：当 `server.instance_id` 变化且当前活跃程序数少于重启前时，持续锁定 `latest.json`，直到恢复数量追平或手动执行 `--force` 接受新基线。
3. **重启前归档**：实例 ID 变化后的首次快照，自动将旧 `latest.json` 备份进 `pre-restart/`（默认保留最近 30 份）。

全程使用 `rex --autostart=false`，绝不会在服务关闭时误拉起空服务。

## 隐私与权限保护

- **最小权限落盘**：快照脚本与 `launchd` 任务默认以 `umask 077` 运行，目录权限 `0700`、快照文件权限 `0600`（`rex-aed-schedule.sh doctor` 会自动巡检权限）。
- **默认不保存终端屏幕内容**：`--tail-lines` 默认值为 `0`，避免把终端输出中的 token、ID 或内部日志写入磁盘；如需记录远端 SSH 上下文，可通过 `--tail-lines 25` 或环境变量 `REX_AED_TAIL_LINES=25` 按需开启。
- **保留数量可控**：`history/` 默认保留最近 `96` 份（`--keep`），`pre-restart/` 默认保留最近 `30` 份（`--keep-pre-restart`，设为 `0` 禁用清理）。

## 自动恢复支持矩阵

| 程序 / 类型 | 识别与恢复方式 | `safe` 模式 | `all` 模式 |
| --- | --- | :---: | :---: |
| `agy` | 精准恢复原 `--conversation=<id>` 对话 | 支持 | 支持 |
| `codex` | 精准恢复原 `codex resume <session_id>` 会话 | 支持 | 支持 |
| `lazyvim` / `nvim` | 启动 `lazyvim .` 并自动执行 `persistence.load` 与 `Snacks.explorer.reveal` | 支持 | 支持 |
| `pnpm` / 开发服务 | 重新运行识别到的启动命令（如 `pnpm dev`） | — | 支持 |
| `ssh` | 重连 `ssh <host>`（快照 JSON 保留远端终端 `tail` 与上下文方便后续恢复） | — | 支持 |

## 命令行参考

| 脚本 | 常用参数 / 子命令 |
| --- | --- |
| `scripts/rex-aed-schedule.sh` | `doctor` · `install [--interval 300]` · `status` · `run [--force]` · `uninstall` |
| `scripts/rex-snapshot.py` | `[--force]` · `[--force-history]` · `[--keep 96]` · `[--keep-pre-restart 30]` · `[--tail-lines 0]` · `[--quiet]` |
| `scripts/rex-restore.py` | `--list` · `--dry-run` · `--into-existing` · `--resume-mode none\|safe\|all` · `--session <label>` · `--tab <label>` · `--snapshot <path>` |

完整 Agent 协作流程、首次配置引导策略与恢复后核验指南请参阅 [SKILL.md](./SKILL.md)。
