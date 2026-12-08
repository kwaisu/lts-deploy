---
name: "lts-deploy"
description: "LTS 环境部署的主工作流（工作流入口）。当用户要求给客户环境部署 Gitee 产品、做 POC 环境搭建、在线/离线部署、或\"把环境装起来\"时加载；负责确定部署类型、收集输入、按顺序驱动主机预检、代码或离线包准备、基础环境部署、应用部署与验收，并维护部署状态与最终报告。"
compatibility: "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
metadata:
  version: "1.1.0"
  homepage: "https://github.com/kwaisu/lts-deploy"
  tags: "deployment,ansible,gitee,lts"
---

# LTS 环境部署总工作流

这是一个由 9 个技能组成的环境部署工作流。你的职责是：**先确定部署类型，再按阶段逐个加载子技能**，每阶段产出物齐备才进入下一阶段。

```
lts-deploy              ← 本技能：编排与门禁
├── lts-deploy-inputs   ← 阶段 1：收集参数，生成部署计划
├── lts-deploy-host     ← 阶段 2：SSH 接入与主机预检（/data、root、磁盘）
├── lts-deploy-online   ← 阶段 3a（online）：公网依赖检查 + clone 两个仓库到 /data
│   或 lts-deploy-offline ← 阶段 3b（offline）：wget 三个离线包 + 解压 + 自检
├── lts-deploy-base     ← 阶段 4：执行 one-ansible setup.sh + 基础环境门禁
│   └─（仅 offline）回到 lts-deploy-offline 第三节：重启 ansible 容器、重建 chart 索引、重启 registry
├── lts-deploy-apps     ← 阶段 5：gitee-ansible 应用产品部署
├── lts-deploy-autotest ← 阶段 5b：接口自动化（覆盖本次部署的全部产品）+ 报告归档
└── lts-deploy-verify   ← 阶段 6：验收（Pod/Helm/访问入口）与报告
```

## 启动：先判断部署类型

用户消息里若已说明在线或离线，直接用；否则用提问工具（Claude Code `AskUserQuestion`；其他宿主用等价的提问工具）二选一（在线部署 / 离线部署），并说明差异：

| 部署类型 | 代码来源 | 镜像与 Chart 来源 | 网络要求 |
|---|---|---|---|
| 在线 `online` | 目标服务器 `git clone` 指定仓库与分支 | 公网镜像仓库 `docker-hub.gitee.work`、公网 chart 仓库 | 目标服务器能访问公网 |
| 离线 `offline` | 目标服务器 `wget` 离线安装包后解压到 `/data` | 离线包内置镜像与 Chart，导入本地 registry / chartmuseum | 只要能访问离线包地址（或离线包已在服务器上） |

部署类型决定 `lts-deploy-inputs` 要收集哪些字段，两种类型的参数表不同，**不要用在线参数套离线流程**。

## 运行目录、日志与状态

在本机当前工作目录下建立一次运行的目录，后续所有阶段读写同一份状态和同一份日志：

```
./.lts-deploy/<run-id>/            # run-id 例：20261202-1147-poc-online
├── plan.json                      # 部署计划（阶段 1 产出，后续阶段只读）
├── plan.md                        # 给人看的计划摘要
├── state.json                     # 阶段状态机
├── deploy.log                     # ★ 时间线：每条命令 START/END/rc、轮询进度、阶段结论、失败原因
├── output.log                     # ★ 全部命令的完整输出（连续追加，可直接 tail -f）
├── logs/                          # ★ 每条命令的完整输出（分阶段）
│   ├── 10-host-check.log
│   ├── 20-online-clone.log        # 或 20-offline-download.log / 21-offline-extract.log
│   ├── 30-base-setup.log
│   ├── 31-base-verify.log
│   ├── 41-license.log 42-namespace.log 43-gateway.log 44-one.log 45-demo.log
│   ├── 46-<app>.log               # 每个应用一个
│   ├── 50-autotest.log  51-autotest-collect.log  52-autotest-archive.log
│   └── 90-verify.log
├── autotest/                      # 接口自动化：job 日志、HTML 报告、结果摘要
├── autotest-<timestamp>.tar.gz    # 自动化测试结果归档包
└── report.md                      # 阶段 6 产出
```

远端同时保留原始日志，便于用户直接 SSH 查看：

```
/data/lts-deploy/logs/<run-id>/    # 每条 SSH 命令的原始输出
├── session.log                  # ★ 远端全部命令的连续输出（tail -f 看整体进展）
└── <日志名>.log                 # 与本地 logs/ 同名，按阶段拆分
/data/one-ansible/log/ansible.log  # one-ansible 自带日志
/data/gitee-ansible/log/ansible.log# gitee-ansible 自带日志
```

### 日志约定（每个阶段都必须遵守）

所有命令都要落日志，且**SSH 到远端执行的命令要同时在远端和本机持续追加写**——SSH 断线后远端日志仍在，用户重新登录也能看到。

在每条命令前先定义下面几个函数（每个 bash 调用独立，需重新定义）：

```bash
export RUN="$PWD/.lts-deploy/<run-id>"; export RUN_ID="<run-id>"
export RLOG_DIR="/data/lts-deploy/logs/$RUN_ID"      # 远端日志目录（master 上）
mkdir -p "$RUN/logs"
log_line() { printf '[%s] %-7s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$1" "$2" >> "$RUN/deploy.log"; }
# 本机命令：run_log <日志名> <说明> -- <命令...>
run_log() { local s=$1 desc=$2; shift 3; log_line START "$desc"; "$@" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"; local rc=${PIPESTATUS[0]}; log_line END "rc=$rc $desc"; return $rc; }
# 远端 heredoc：lts_ssh <日志名> <说明> <<'REMOTE' ... REMOTE
lts_ssh() { local s=$1 desc=$2
  log_line START "$desc"
  "${SSH[@]}" "mkdir -p '$RLOG_DIR'; bash -c 'set -o pipefail; bash -s 2>&1 | tee -a \"$RLOG_DIR/$s.log\" \"$RLOG_DIR/session.log\"'" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"
  local rc=${PIPESTATUS[0]}; log_line END "rc=$rc $desc"; return $rc; }
# 远端单行命令：lts_ssh_run <日志名> <说明> <命令>（命令走 stdin，避免本机提前展开变量）
lts_ssh_run() { local s=$1 desc=$2; shift 2
  log_line START "$desc"
  printf '%s\n' "$*" | "${SSH[@]}" "mkdir -p '$RLOG_DIR'; bash -c 'set -o pipefail; bash -s 2>&1 | tee -a \"$RLOG_DIR/$s.log\" \"$RLOG_DIR/session.log\"'" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"
  local rc=${PIPESTATUS[1]}; log_line END "rc=$rc $desc"; return $rc; }
```

规则：

1. **远端命令不再直接写 `"${SSH[@]}"`**：多行脚本用 `lts_ssh`，单行命令用 `lts_ssh_run`；本地命令（`git ls-remote`、本机 `curl` 等）用 `run_log`。两者都会在 `deploy.log` 记 START/END 与退出码。
2. **双份持续写**：远端 `$RLOG_DIR/<日志名>.log`、本机 `logs/<日志名>.log` 都是 `tee -a` 追加，边执行边写；命令还在跑时就能 `tail -f` 看到。
3. **`deploy.log` 只记"说明"，不记含密码的命令原文**。`setup.sh -p '...'`、`sshpass -p ...` 这类命令，说明写成「后台执行 setup.sh（离线，密码已隐藏）」；明文只出现在远端进程参数里，不写日志。
4. **长任务**（`setup.sh`、`ansible-playbook`、大包解压）用远端后台 + 独立日志，避免占住 SSH：

   ```bash
   lts_ssh_run 30-base-setup "后台执行 one-ansible setup.sh（离线）" \
     "mkdir -p '$RLOG_DIR' && cd /data/one-ansible && setsid nohup bash setup.sh -p '<ssh_pass>' --type offline ... > '$RLOG_DIR/30-base-setup.log' 2>&1 < /dev/null & echo started"
   ```

   之后每 30~60 秒轮询并把远端日志最后一行写进时间线：

   ```bash
   log_line POLL "$("${SSH[@]}" "tail -n 1 '$RLOG_DIR/30-base-setup.log'" 2>/dev/null)"
   ```

   结束后 `"${SSH[@]}" "cat '$RLOG_DIR/30-base-setup.log'" | tee -a "$RUN/logs/30-base-setup.log"` 把完整日志拉回本机。
5. **每个阶段结束写一行汇总**：`log_line SUMMARY "base-ready：节点 3/3 Ready，系统 Pod 0 异常"`；失败写 `log_line FAIL "<阶段>: <一行原因>（logs/xx.log）"`，并把 `state.json` 的 `stage` 置为 `failed`。
6. 阶段日志文件名用固定前缀（见上面的目录树），同一阶段多次执行时追加写，不覆盖。
7. 运行目录一旦建立，后续所有命令都在同一工作目录执行；不要中途 `cd` 到别处，确需切换时用绝对路径引用 `$RUN`。

### 用户怎么查进展

部署过程中随时可以（在对话里也可以直接贴这些命令）：

```bash
tail -f .lts-deploy/<run-id>/deploy.log        # 时间线：正在执行什么、到哪一步
tail -f .lts-deploy/<run-id>/output.log        # 全部命令的连续输出（最直观）
grep -E 'START|END|FAIL|SUMMARY' .lts-deploy/<run-id>/deploy.log   # 只看阶段与命令边界
tail -n 50 .lts-deploy/<run-id>/logs/30-base-setup.log             # 某个阶段的输出
ssh root@<master-ip> 'tail -f /data/lts-deploy/logs/<run-id>/session.log'  # 远端连续输出
```

每次向用户汇报时，附上「当前阶段 / 最近一条日志 / 日志文件路径」，不要只说"正在部署"。

`state.json` 的阶段顺序固定为：

```json
{
  "runId": "20261202-1147-poc-online",
  "mode": "online",
  "stage": "inputs-ready | host-ready | base-ready | apps-ready | autotest-done | verified | failed",
  "history": [{ "stage": "inputs-ready", "at": "2026-12-02T11:50:00+08:00" }]
}
```

状态规则：

- 每完成一个阶段立即推进 `stage` 并 append `history`，同时写一条 `SUMMARY` 日志。
- 进入下一阶段前确认 `stage` 是预期的上一个值；不匹配就先说明"当前处于 X，不能直接做 Y"。
- 失败时 `stage` 记为 `failed`，`history` 与 `deploy.log` 都写清失败阶段和原因；**不要删除已有日志与产出**，修复后从失败阶段继续（日志追加写）。
- 同一环境重复执行时，先读旧 `plan.json`、`state.json` 和 `deploy.log` 判断是新建、续跑还是重装；重装必须单独确认。

## 执行顺序与门禁

| 阶段 | 加载技能 | 门禁（不满足就停下问用户，不许绕过） |
|---|---|---|
| 1 | `lts-deploy-inputs` | 必填参数齐全；域名/命名空间/应用清单已确认；生产环境已显式确认 |
| 2 | `lts-deploy-host` | SSH 能登录且是目标机器；root 或可 sudo；`/data` 可创建且有足够空间；内核/系统版本满足 one-ansible 要求 |
| 3a / 3b | `lts-deploy-online` / `lts-deploy-offline` | 在线：公网依赖可达、两个仓库在 `/data` 且分支正确；离线：三个包校验通过、解压后关键目录自检通过 |
| 4 | `lts-deploy-base` | `setup.sh` 执行成功；节点 Ready；系统 Pod 无异常；registry/chart 仓库/ansible 容器正常 |
| 4b（仅 offline） | `lts-deploy-offline` 第三节 | `ansible_deploy` 能看到 `/data/gitee-ansible`；chart 全部上传成功；registry 重启后 active |
| 5 | `lts-deploy-apps` | 先改 `hosts.example` 的 `[kubectl]`/`[license_server]` 为 master IP 并 ping 通过；前置（license、命名空间、网关、gitee-one）成功；每个应用执行后再检查 Pod |
| 5b | `lts-deploy-autotest` | license 已激活（需用户确认）；execProduct 只含本次实际部署的产品；Job 完成后才归档，禁止中途停止/重跑 |
| 6 | `lts-deploy-verify` | 用户要求的应用全部部署完成或明确记录跳过原因；autotest 结果已归档或明确记录跳过 |

阶段 3 的 Pod 门禁是硬性的：基础环境没跑起来就执行应用 playbook，只会得到连锁失败。检查不通过时，先按对应技能的排障章节处理（`kubectl describe` / `logs` / `events`），仍不通过就把选择权交回用户（继续等待 / 中止 / 人工处理），不要自行跳过。

## 部署前必须展示给用户

1. 部署计划摘要（类型、目标服务器、仓库与分支、域名、命名空间、应用清单、production/https、离线包来源）。
2. 阶段 3 将要执行的完整命令（`setup.sh` 参数、或离线包解压与 `ansible-playbook` 命令）。
3. 阶段 4 每个应用对应的 playbook 与 `-e` 变量。

用户确认后才执行。**生产环境（`production=true`）**、目标命名空间已存在、`gitee-one` 已部署、以及任何卸载/删除类操作，都必须单独确认，不能复用上一次的"继续"作为批准。

## 汇报口径

- 每个阶段结束给一条短进度（做了什么、结果、下一步），不要粘贴大段 ansible 输出；原始输出保存在 `/data/lts-deploy/logs/<run-id>/`。
- 阶段 5 用表格汇总：应用 → 状态（✅ 成功 / ⏭️ 跳过 / ❌ 失败）→ Pod 数 → 访问地址 → 备注。
- 明确写出未完成项与风险（例如"gitee-cloudide 因未安装 code 被跳过"），不要用"部署完成"概括有失败的流程。

## 禁止事项

- 不要跳过 `lts-deploy-host` 直接执行部署命令（会踩到 `/data` 不存在、密码错误、系统版本不符）。
- 不要在目标服务器上执行 `rm -rf /data`、`kubectl delete ns`、`helm uninstall` 等破坏性操作，除非用户明确要求并已确认影响范围。
- 不要把密码、license、镜像仓库凭据写进 `plan.md` / `report.md` / 对话正文。
- 不要修改 `/data/one-ansible`、`/data/gitee-ansible` 里受版本控制的文件后既不说明也不留痕；需要改 `group_vars` 时按技能说明先备份并记录改了哪个文件、哪个键。
