# LTS 环境部署 preset（`@local/dsh-lts-deploy`）

一个 DSH **Agent preset（预设）工作流**，由 9 个 skill（技能）组成：把 Gitee 产品部署到客户 Kubernetes 环境。支持**在线部署**与**离线部署**两种类型，覆盖从参数收集、SSH 接入、仓库/离线包准备、one-ansible 基础环境部署，到 gitee-ansible 应用部署与最终验收的完整链路。

## 技能组成

| 技能 | 职责 |
|---|---|
| `lts-deploy` | **主工作流**：判断在线/离线，维护运行目录与状态机，按阶段编排并守门禁 |
| `lts-deploy-inputs` | 收集并校验参数，产出 `plan.json` / `plan.md`（两种类型的参数表不同） |
| `lts-deploy-host` | SSH 接入约定（密钥/密码、长任务后台执行）与主机预检（root、`/data`、磁盘、系统、已有集群） |
| `lts-deploy-online` | 在线：公网依赖检查 + 把 one-ansible / gitee-ansible 克隆到 `/data` 并校验分支 |
| `lts-deploy-offline` | 离线：`wget` 三个离线包 + 校验 + 解压到 `/data` + 自检；基础环境完成后再做"制品生效"（重启 ansible 容器、重建 chart 索引、重启 registry） |
| `lts-deploy-base` | 执行 one-ansible `setup.sh`（在线/离线参数差异、长任务跟踪）、补装可选组件、基础环境 Pod 门禁 |
| `lts-deploy-apps` | gitee-ansible：先把 `hosts.example` 的 `[kubectl]`/`[license_server]` 改成 master IP 并校验连通，再改 `deploy-config.yml`，按序执行 license → ns → gateway → gitee-one → demo → 各应用 playbook |
| `lts-deploy-autotest` | 应用部署完成后自动执行接口自动化（`execProduct` 按实际部署产品生成），等待 Job 完成、抓日志、定位并打开 HTML 报告页，最后归档报告与日志 |
| `lts-deploy-verify` | 验收：节点、系统 Pod、应用 Pod/Helm、网关与域名访问，产出 `report.md` |

## 用户需要提供什么

**两种类型都需要的**：目标服务器（master IP、可选 node IP、HA、SSH 用户/端口/认证方式）、域名、命名空间、要部署的应用清单、是否生产（`production`）、是否 HTTPS、license 服务器地址。

**仅在线**：one-ansible 与 gitee-ansible 的仓库地址与分支（默认 `release-poc-7.2.0`）、可选的镜像仓库/Chart 仓库覆盖地址。

**仅离线**：one-ansible 综合离线包、gitee-ansible playbook 包、gitee-ansible 制品包的下载地址或服务器上的路径，以及可选的校验和。

技能会把这些写进运行目录 `./.lts-deploy/<run-id>/plan.json`，敏感值（SSH 密码、仓库令牌）单独放 `secrets.env`（权限 600），不进计划正文。

## 安装

本仓库既是源码，也是一个可直接安装的 DSH bundle（`package.json` + `cordis.patch.yml`），**没有构建步骤、没有 install 脚本**。安装后得到名为 **LTS 环境部署** 的 agent preset（id `lts-deploy`，order 22），包含全部 9 个技能。

要求：DSH `0.2.2-rc.1` 或更高；Git 方式需要本机能访问 GitHub（或已配置代理）。

### 方式一：只给一个 Git 仓库地址（推荐）

在 DSH 的 **插件页 → 安装第三方插件**，填：

```
git+https://github.com/kwaisu/lts-deploy.git
```

也可以填 pnpm 的 GitHub 简写 `github:kwaisu/lts-deploy`（已实测可装）。安装器会先 `git ls-remote` 探测仓库，再由 pnpm 拉取这个仓库的当前提交；没有构建脚本，不会触发构建授权。

装好后在插件页确认「LTS 环境部署」处于启用状态，**新建会话**并在 preset 选择器里选它即可。

也可以直接让 agent 装：

```text
用 plugin_manager 的 install_bundle 安装 git+https://github.com/kwaisu/lts-deploy.git
```

> Git 安装锁定的是安装时的提交；要升级到仓库最新版本，用插件页的更新/重装，或让 agent 先 remove_bundle 再 install_bundle。

### 方式二：安装包文件（离线 / 内网）

仓库里的 `dist/lts-deploy-1.1.0.tgz`（46KB）是打好的安装包，含 preset 声明、9 个技能、locale、图标与自检脚本。插件页可以填直链：

```
https://raw.githubusercontent.com/kwaisu/lts-deploy/main/dist/lts-deploy-1.1.0.tgz
```

（`https://github.com/kwaisu/lts-deploy/raw/main/dist/lts-deploy-1.1.0.tgz` 也可以，但会多一次 302 跳转、明显更慢。）或把 tgz 下载到本机后填绝对路径 `/path/to/lts-deploy-1.1.0.tgz`（已实测）。改了技能后重新打包：

```bash
pnpm pack --pack-destination dist
mv dist/local-dsh-lts-deploy-<version>.tgz dist/lts-deploy-<version>.tgz
```

### 方式三：本地目录（开发调试）

让 agent 执行：

```text
用 plugin_manager 的 install_bundle 安装 /绝对路径/lts-deploy
```

安装后同样到插件页确认启用，并在新会话选择「LTS 环境部署」。

### 方式四：只用技能（通用 skills 包，支持 Claude Code）

不需要 preset、只想在现有 agent 里加这套技能时，用 `dist/lts-deploy.zip`（9 个技能 + 安装脚本，同时是一个合法的 Claude Code 插件）。

```bash
unzip -d lts-deploy lts-deploy.zip && cd lts-deploy

# DSH
./install.sh                              # ${DSH_HOME:-~/.dsh}/skills
./install.sh --dsh-project /path/to/repo  # <repo>/.dsh/skills
./install.sh --dsh-dest /path/to/skills   # 指定技能根目录

# Claude Code
./install.sh --claude                     # ~/.claude/skills
./install.sh --claude-project /path/to/repo   # <repo>/.claude/skills
claude --plugin-dir "$PWD"                # 或按插件加载（会话级）
claude --plugin-dir /path/to/lts-deploy.zip   # 直接用 zip
```

- DSH：任何挂载了 `skill-filesystem` + `tool-skill` 的 preset（standard / cordis / 自定义）都能发现这些技能；已安装本 bundle 的话无需再装。
- Claude Code：技能会变成 `/lts-deploy` 等斜杠命令，也可以自然语言触发；包根目录带 `.claude-plugin/plugin.json`，`claude plugin validate .` 可校验。
- 跨宿主的工具名差异（提问工具、`present` 等）见包内 `README.md` 的「跨宿主兼容说明」。

### 方式五：Agent Skills 规范版（`dist/agent-skills/`）

`dist/agent-skills/` 是按 [Agent Skills 规范](https://agentskills.io/specification) 生成的一套技能目录：每个技能只保留规范允许的 frontmatter 字段（`name`、`description`、`compatibility`、`metadata`），去掉宿主私有字段，适合严格按规范分发、做格式校验或接入其它 agent 平台。

```bash
# 直接复制到任一兼容 Agent Skills 的技能根目录
cp -R dist/agent-skills/lts-deploy* ~/.claude/skills/
cp -R dist/agent-skills/lts-deploy* "${DSH_HOME:-~/.dsh}/skills/"

# 校验 / 源技能改动后重新生成
python3 scripts/build_agent_skills.py --check
python3 scripts/build_agent_skills.py
```

`dist/agent-skills/README.md` 里有技能清单与使用说明；**每个技能还单独打了 zip**，放在 `dist/skill-zips/<技能名>.zip`（zip 根为技能目录，可直接上传或 `unzip -d <技能根>` 安装）。生成逻辑在 `scripts/build_agent_skills.py`（只保留规范字段、校验长度与命名、生成单技能 zip、替换宿主私有说法）。

### 安装后自检

- 插件页能看到 bundle「LTS 环境部署」，`preset-lts-deploy` 行 `enabled=true / active`；
- 新建会话，preset 选择器出现「LTS 环境部署」（若页面已开着，先刷新一次）；
- 会话里让 agent "列出可用技能"，应看到 9 个 `lts-deploy-*` 技能；
- 仓库内可跑 `python3 scripts/check_bundle.py` 校验 bundle 完整性（输出 `[OK]`）。

## 使用示例

在线部署：

```text
给客户环境做在线部署：
master 192.168.48.26，单机，root/密码登录
one-ansible 和 gitee-ansible 都用 release-poc-7.2.0 分支
域名 poc.gitee.work，命名空间 gitee
部署 code、pipe、scan，demo 初始化打开，非生产
```

离线部署：

```text
离线部署：
master 192.168.48.26，root/密钥
one 包 https://.../one-ansible-offline.tar.gz
gitee playbook 包 https://.../gitee-ansible-playbook-7.2.0.tar.gz
制品包 https://.../gitee-ansible-artifacts-7.2.0.tar.gz
域名 poc.gitee.work，命名空间 gitee，部署 code、team、wiki
```

## 日志与进度查询

每次部署在运行目录下生成完整日志。**每条 SSH 到目标机器的命令都会在远端和本机各写一份、边执行边追加**，SSH 断线后远端仍保留，部署过程中随时可查进展：

```
./.lts-deploy/<run-id>/
├── deploy.log      # 时间线：每条命令 START/END/rc、轮询进度、阶段 SUMMARY、失败原因
├── output.log      # 全部命令的连续完整输出（最直观，可直接 tail -f）
├── logs/           # 每条命令的完整输出，按阶段命名
│   ├── 00-inputs.log  10-host-check.log  20-online-clone.log
│   ├── 30-base-setup.log  31-base-verify.log
│   ├── 41-license.log 42-namespace.log 43-gateway.log 44-one.log 45-demo.log 46-<app>.log
│   └── 90-verify.log
├── plan.json / plan.md / state.json / report.md
```

```bash
tail -f .lts-deploy/<run-id>/deploy.log                    # 看当前在做什么
tail -f .lts-deploy/<run-id>/output.log                    # 看全部命令的实时输出
grep -E 'START|END|FAIL|SUMMARY' .lts-deploy/<run-id>/deploy.log
tail -n 50 .lts-deploy/<run-id>/logs/30-base-setup.log     # 某阶段完整输出
ssh root@<master-ip> 'tail -f /data/lts-deploy/logs/<run-id>/session.log'         # 远端全部命令的连续输出
ssh root@<master-ip> 'tail -f /data/lts-deploy/logs/<run-id>/30-base-setup.log'   # 远端某一阶段
```

远端对应目录：`/data/lts-deploy/logs/<run-id>/`（每条命令一份，与本地同名），另有 one-ansible `/data/one-ansible/log/ansible.log`、gitee-ansible `/data/gitee-ansible/log/ansible.log`。日志里不写入 SSH 密码、license、仓库令牌等敏感值（含密码的命令只记说明，不记原文）。

实现方式：技能内统一用 `lts_ssh`（heredoc）/`lts_ssh_run`（单行）包裹 SSH 命令，远端用 `bash -c 'set -o pipefail; bash -s 2>&1 | tee -a …'` 落盘，本机再 `tee -a` 一份，两侧都是追加写；退出码经 `pipefail` 透传，失败不会被 `tee` 吞掉。

## 部署后自动测试与归档

应用清单部署完成后，默认自动进入接口自动化（`apiAutotest=false` 可跳过）：

1. 按本次实际部署的产品生成 `execProduct`（不会写死全产品；cloudide 映射为 `ide`，ops/sense/backup 等不支持项自动跳过）；
2. 打开 `nodeport_enabled: true`，让报告页可从外部访问（默认 32500）；
3. 执行 `gitee-api-autotest.yml`，等待 api-test Job 完成（约 40 分钟，team 约 15 分钟）；
4. 抓取 Job 日志、定位 HTML 报告路径、打开报告页；
5. 归档到 `./.lts-deploy/<run-id>/autotest-<timestamp>.tar.gz`（含 Job 日志、HTML 报告、结果摘要、meta.json）。

**前置：license 必须已注册激活**；测试期间不要切换租户、不要中止任务（README 明确禁止，会产生脏数据）。超过 90 分钟未完成时不会强行中止，而是报告现状等待人工决定。

## 前置要求

- **操作机（运行 DSH 的机器）**：`ssh`（密码认证时还需 `sshpass`）、`git`、能访问目标服务器；若离线包在远端，`wget` 在目标服务器上执行。
- **目标服务器**：root 权限、内核 ≥ 4.0、受支持的 Linux 发行版（CentOS 7.6/7.9、Kylin V10 等）、`/data` 可用 ≥ 100G、能免密/密码 SSH 到集群其他节点。
- **离线部署额外要求**：离线包必须包含预置的 `/data/docker-registry`（镜像）与 `/data/chartmuseum`（chart），否则集群会起来但所有 Pod `ImagePullBackOff`。

## 关键安全设计

- 部署是破坏性操作：执行 `setup.sh` 与每个产品 playbook 前都会展示具体命令与影响范围；`production=true`、已存在命名空间、已部署 `gitee-one`、卸载/重装都必须单独确认。
- 失败即停：不跳步、不自动反复重试同一失败命令；报告失败阶段、原始错误摘要与已完成部分。
- 不覆盖用户改动：在线更新仓库遇到本地改动会停下询问；离线解压后目录不符合预期会先自检再继续。
- 长任务不占前台：所有 `setup.sh`、`ansible-playbook`、大包解压都用远端 `setsid nohup` + 日志 + 轮询，日志统一在 `/data/lts-deploy/logs/<run-id>/`。

## 与仓库版本的关系

技能里的命令按 **one-ansible / gitee-ansible `release-poc-7.2.0`** 分支校正，并记录了脚本与 README 的差异（例如 `setup.sh` 默认不装 istio、`--install_istio` 等参数实际不可用、离线不自动导入镜像）。换分支前先按 `docs/analysis/` 里的两份分析复核命令。

## 自检

```bash
python3 scripts/check_bundle.py
```

校验 preset 声明、9 个技能的 frontmatter 与目录一致性、locale、分析文档引用，全部通过输出 `[OK]`。

## 目录

```text
├── package.json                # bundle 清单（dsh.bundle.patch）
├── cordis.patch.yml            # preset 声明 + 插件清单 + skills 挂载
├── locale/{zh,en}.json         # 插件市场的名称/描述
├── icon.svg
├── dist/lts-deploy-1.1.0.tgz   # bundle 安装包（preset + 技能，可直接下载安装）
├── dist/lts-deploy.zip         # 通用 skills 包（9 个技能 + install.sh + Claude Code 插件清单）
├── dist/agent-skills/          # Agent Skills 规范版技能集合（9 个技能目录 + README）
├── dist/skill-zips/            # 每个技能一个 zip（<技能名>/SKILL.md 为根）
├── scripts/check_bundle.py     # bundle 自检脚本（含日志约定校验）
├── scripts/build_agent_skills.py  # 生成/校验 Agent Skills 规范版（dist/agent-skills/）
├── skills/                     # 9 个技能
│   ├── lts-deploy/
│   ├── lts-deploy-inputs/
│   ├── lts-deploy-host/
│   ├── lts-deploy-online/
│   ├── lts-deploy-offline/
│   ├── lts-deploy-base/
│   ├── lts-deploy-apps/
│   ├── lts-deploy-autotest/
│   └── lts-deploy-verify/
└── docs/analysis/              # 两个仓库的逐项分析（命令与证据）
    ├── one-ansible.md
    └── gitee-ansible.md
```
