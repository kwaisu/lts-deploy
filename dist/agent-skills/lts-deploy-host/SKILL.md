---
name: "lts-deploy-host"
description: "目标服务器 SSH 接入与主机预检技能。当部署计划已生成、需要在目标环境执行任何命令之前加载；负责验证 SSH 登录、root 权限、/data 目录与磁盘容量、操作系统与内核版本、集群现状，并建立统一的远程执行与日志约定。"
compatibility: "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
metadata:
  version: "1.1.0"
  homepage: "https://github.com/kwaisu/lts-deploy"
  tags: "deployment,ansible,gitee,lts"
---

# SSH 接入与主机预检

本技能解决两件事：**怎么连**（统一的远程执行方式）和**能不能装**（预检清单）。预检不通过就不要进入 `lts-deploy-online` / `lts-deploy-offline`。

## 日志（本阶段必须写）

```bash
export RUN="$PWD/.lts-deploy/<run-id>"; export RUN_ID="<run-id>"
export RLOG_DIR="/data/lts-deploy/logs/$RUN_ID"      # 远端日志目录（master 上）
mkdir -p "$RUN/logs"
log_line() { printf '[%s] %-7s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$1" "$2" >> "$RUN/deploy.log"; }
run_log() { local s=$1 desc=$2; shift 3; log_line START "$desc"; "$@" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"; local rc=${PIPESTATUS[0]}; log_line END "rc=$rc $desc"; return $rc; }
# 远端 heredoc：脚本走 stdin，远端 tee 一份到 $RLOG_DIR/<日志名>.log，本机同时 tee
lts_ssh() { local s=$1 desc=$2
  log_line START "$desc"
  "${SSH[@]}" "mkdir -p '$RLOG_DIR'; bash -c 'set -o pipefail; bash -s 2>&1 | tee -a \"$RLOG_DIR/$s.log\" \"$RLOG_DIR/session.log\"'" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"
  local rc=${PIPESTATUS[0]}; log_line END "rc=$rc $desc"; return $rc; }
# 远端单行命令：命令文本走 stdin，避免引号/变量被本机提前展开
lts_ssh_run() { local s=$1 desc=$2; shift 2
  log_line START "$desc"
  printf '%s\n' "$*" | "${SSH[@]}" "mkdir -p '$RLOG_DIR'; bash -c 'set -o pipefail; bash -s 2>&1 | tee -a \"$RLOG_DIR/$s.log\" \"$RLOG_DIR/session.log\"'" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"
  local rc=${PIPESTATUS[1]}; log_line END "rc=$rc $desc"; return $rc; }
```

- 本阶段日志名：`10-host-check.log`
- **远端命令一律用 `lts_ssh`（heredoc）/`lts_ssh_run`（单行）**，不要直接写 `"${SSH[@]}"`；本地命令用 `run_log`。
- 双份持续落盘：远端 `$RLOG_DIR/<日志名>.log` 与本机 `logs/<日志名>.log` 都是追加写、边执行边写；SSH 断开后远端日志仍保留，可重新登录查看。
- 说明里不要出现密码、license、仓库令牌；长任务（下载/解压/playbook）仍用远端 `setsid nohup` + 轮询 `log_line POLL`。
- 阶段结束写 `log_line SUMMARY "<一句话结论，含通过/失败项数量>"`；失败写 `log_line FAIL "<阶段>: <一行原因>（logs/<文件>.log）"`。

## 一、统一的远程执行约定

后续所有技能都使用同一套写法，避免"这条命令在哪执行"的歧义。

### 1.1 连接参数

从 `plan.json` 读取：`target.masterIp`、`target.sshUser`（默认 `root`）、`target.sshPort`（默认 22）、`target.sshAuth`。

密钥方式：

```bash
export MASTER="192.168.48.26" SSH_USER="root" SSH_PORT="22"
SSH=(ssh -p "$SSH_PORT" -o BatchMode=yes -o ConnectTimeout=10 \
     -o ServerAliveInterval=30 -o ServerAliveCountMax=6 \
     -o StrictHostKeyChecking=accept-new "$SSH_USER@$MASTER")
```

密码方式（需要本机有 `sshpass`，先 `command -v sshpass` 检查；没有就征得用户同意后安装，或请用户配置密钥）：

```bash
SSH=(sshpass -p "$SSH_PASS" ssh -p "$SSH_PORT" -o ConnectTimeout=10 \
     -o ServerAliveInterval=30 -o StrictHostKeyChecking=accept-new "$SSH_USER@$MASTER")
```

**密码不要出现在命令行参数里被日志记录**：优先用 `SSHPASS` 环境变量 + `sshpass -e`，并把密码放在运行目录的 `secrets.env`（权限 600），用 `set -a; . ./.lts-deploy/<run-id>/secrets.env; set +a` 载入。对话里不要回显密码。

### 1.2 执行短命令

```bash
lts_ssh 10-host-check "示例：执行短命令" <<'REMOTE'
set -euo pipefail
hostname; uname -r
REMOTE
```

### 1.3 执行长命令（ansible playbook、setup.sh、解压大包）

**不要**直接用前台 ssh 跑几十分钟的命令。统一用"远端后台 + 日志 + 轮询"：

```bash
RUN_ID=20261202-1147-poc-online
LOG_DIR="/data/lts-deploy/logs/$RUN_ID"

lts_ssh_run 10-host-check "示例：后台执行长命令" "mkdir -p '$LOG_DIR' && cd /data/one-ansible && \
  setsid nohup bash setup.sh -p '<pass>' --type offline --ha false --master-ip 192.168.48.26 \
  > '$LOG_DIR/10-one-ansible.log' 2>&1 < /dev/null & echo started \$!"
```

轮询（每次间隔 30~60 秒，不要高频刷）：

```bash
"${SSH[@]}" "tail -n 40 '$LOG_DIR/10-one-ansible.log'; \
  pgrep -f 'setup.sh|ansible-playbook' >/dev/null && echo STATE=RUNNING || echo STATE=FINISHED"
```

判断完成：进程消失且日志出现成功标志（技能里逐条给出），或日志出现明显报错。**只看到进程消失不等于成功**。

### 1.4 日志目录

所有阶段的远端日志统一放 `/data/lts-deploy/logs/<run-id>/`，文件名带阶段序号前缀：

```
10-one-ansible.log      20-offline-extract.log
30-gitee-license.log    31-gitee-ns.log
41-gitee-one.log        42-gitee-code.log ...
90-verify.log
```

## 二、预检清单

一次性收集（一条命令返回全部信息，减少往返）：

```bash
lts_ssh 10-host-check "主机预检清单" <<'REMOTE'
set -uo pipefail
echo "== whoami =="; id -un; id -u
echo "== os =="; cat /etc/os-release 2>/dev/null | sed -n '1,6p'
echo "== kernel =="; uname -r; uname -m
echo "== hostname =="; hostname
echo "== cpu/mem =="; nproc; free -g | sed -n '1,2p'
echo "== disk =="; df -h / /data 2>/dev/null
echo "== data dir =="; ls -ld /data 2>/dev/null || echo "NO /data"
echo "== tools =="; for c in git curl wget tar python3 nerdctl kubectl helm nc ss; do printf "%-8s %s\n" "$c" "$(command -v $c || echo MISSING)"; done
echo "== k8s =="; kubectl get node 2>/dev/null | head -5 || echo "NO CLUSTER"
echo "== ports =="; ss -lntp 2>/dev/null | awk 'NR==1 || $4 ~ /:(22|80|443|38080|5000|30004)$/' | head -20
echo "== selinux/firewall =="; getenforce 2>/dev/null; systemctl is-active firewalld 2>/dev/null || true
echo "== time =="; date; timedatectl 2>/dev/null | sed -n '1,4p'
REMOTE
```

### 2.1 判定标准

| 检查项 | 通过条件 | 不通过时 |
|---|---|---|
| 登录 | SSH 成功，`id -u` 为 `0` | one-ansible 要求 root 安装；`sshUser` 不是 root 时确认能否 `sudo -i`，否则让用户改用户或提供 root |
| 系统 | CentOS 7.6/7.9、Kylin V10 SP1/SP2/SP3、RedHat 7.6/7.9 等支持列表内 | 其他系统（Ubuntu/Rocky/OpenEuler 等）标记"未验证"，让用户确认是否继续 |
| 内核 | `uname -r` ≥ 4.0 | 低于 4.0 直接阻断 |
| 主机名 | 非 `localhost`，集群内唯一 | 重复或 localhost 时让用户先改（`hostnamectl set-hostname`） |
| 架构 | `x86_64` 或 `aarch64` | 其他架构阻断 |
| CPU/内存 | 单机 POC ≥ 8C/16G（生产按规划） | 低于 8C/16G 提醒用户可能部署失败 |
| 磁盘 | `/data` 可用 ≥ 200G（one-ansible 预检期望 200–500G；离线包约 8G + 镜像/chart + PVC 数据） | 低于 200G 提醒风险，低于 100G 阻断，让用户挂盘或改 `dataDir` |
| `/data` 存在 | 存在且可写 | 不存在则 `mkdir -p /data`（本技能负责创建） |
| 已有集群 | `kubectl get node` 有 Ready 节点 | 已有集群时**不要**执行 one-ansible（会重装 K8s），先问用户是续装应用还是重建 |
| 工具 | git/curl/wget/tar 存在；`nerdctl`/`kubectl`/`helm` 可缺失（one-ansible 会装） | 缺失基础工具时用包管理器安装或离线包内提供 |
| 端口 | 22/80/443/5000/38080/30004 未被无关进程占用 | 被占用时报告冲突，让用户决定改端口或清理 |

### 2.2 准备目录

预检通过后创建运行所需目录：

```bash
lts_ssh_run 10-host-check "准备目录" "mkdir -p /data /data/lts-deploy/logs/$RUN_ID && chmod 755 /data/lts-deploy && df -h /data | tail -1"
```

### 2.3 节点互通（多节点/HA）

- 集群所有节点之间要网络互通；`masterIp` 需要能免密 SSH 到其他节点。
- one-ansible 的 `setup.sh -p <password>` 会用同一密码给所有节点推送公钥；**多节点密码不一致时**必须先手工配置免密，再执行 `setup.sh`（否则会在 ssh-access 阶段失败）。
- 高可用部署还需要 `otherMasterIps`；在执行前用 `ping`/`nc -z <ip> 22` 逐个验证连通。

```bash
for ip in <nodeIps...>; do
  lts_ssh_run 10-host-check "节点互通" "ping -c1 -W2 $ip >/dev/null && echo '$ip ping OK' || echo '$ip ping FAIL'; nc -z -w3 $ip 22 && echo '$ip ssh OK' || echo '$ip ssh FAIL'"
done
```

## 三、产出

1. 把预检结果写成 `./.lts-deploy/<run-id>/host-check.md`：主机、系统、内核、磁盘、已有集群、工具、端口、结论（PASS / WARN / BLOCK）。
2. 预检通过（或用户确认接受 WARN）后，把 `state.json` 的 `stage` 设为 `host-ready`。
3. 向用户回一条摘要：目标机器、系统与内核、`/data` 容量、是否已有集群、需要关注的风险点。

## 四、常见失败与处理

| 现象 | 处理 |
|---|---|
| `Permission denied (publickey,password)` | 认证方式不对：确认用户/端口/密钥路径；`ssh -v` 看协商过程；密码方式确认 sshpass 已装 |
| `Host key verification failed` | 用 `StrictHostKeyChecking=accept-new` 首次接受；不要 `-o UserKnownHostsFile=/dev/null` 长期使用 |
| 登录后 `id -u` 非 0 | 让用户提供 root 或确认 sudo 免密；one-ansible 的 `become` 需要 root |
| `/data` 挂载点是 tmpfs 或容量很小 | 阻断，让用户换独立数据盘并更新 `dataDir` |
| 已有 K8s 集群 | 停止；询问是复用集群只跑 gitee-ansible，还是重装（重装需明确确认，且会重置集群） |
| 目标机器时间偏差大 | `chronyd`/NTP 未同步时先校准，否则证书与 token 校验会异常 |
