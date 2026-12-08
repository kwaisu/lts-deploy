---
name: "lts-deploy-online"
description: "在线部署的制品准备技能。当部署类型为 online 时加载；负责在目标服务器上验证公网依赖、把 one-ansible 与 gitee-ansible 克隆到 /data（含分支校验与幂等更新），为 lts-deploy-base 准备好可执行的基础环境仓库。"
compatibility: "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
metadata:
  version: "1.1.0"
  homepage: "https://github.com/kwaisu/lts-deploy"
  tags: "deployment,ansible,gitee,lts"
---

# 在线部署：仓库与依赖准备

在线部署里，代码来自 Git 仓库，镜像与 chart 来自公网（`docker-hub.gitee.work`、`osc.gitee.work`），one-ansible 的运行资源由 `setup.sh` 现场下载。本技能只做三件事：**验证网络、放好两个仓库、确认分支正确**。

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

- 本阶段日志名：`20-online-clone.log`
- **远端命令一律用 `lts_ssh`（heredoc）/`lts_ssh_run`（单行）**，不要直接写 `"${SSH[@]}"`；本地命令用 `run_log`。
- 双份持续落盘：远端 `$RLOG_DIR/<日志名>.log` 与本机 `logs/<日志名>.log` 都是追加写、边执行边写；SSH 断开后远端日志仍保留，可重新登录查看。
- 说明里不要出现密码、license、仓库令牌；长任务（下载/解压/playbook）仍用远端 `setsid nohup` + 轮询 `log_line POLL`。
- 阶段结束写 `log_line SUMMARY "<一句话结论，含通过/失败项数量>"`；失败写 `log_line FAIL "<阶段>: <一行原因>（logs/<文件>.log）"`。

## 一、公网依赖检查

在目标服务器上验证（不是本机）：

```bash
lts_ssh 20-online-clone "公网依赖检查" <<'REMOTE'
set -uo pipefail
echo "== DNS/HTTPS: 镜像仓库 =="; curl -sS -o /dev/null -w '%{http_code}\n' --max-time 15 https://docker-hub.gitee.work/v2/ || true
echo "== DNS/HTTPS: chart 仓库 =="; curl -sS -o /dev/null -w '%{http_code}\n' --max-time 15 https://osc.gitee.work/repo/api/helm/gitee-helm-prod/index.yaml || true
echo "== DNS: NTP =="; getent hosts ntp.ntsc.ac.cn || echo "NTP resolve FAIL"
echo "== 出口 =="; curl -sS --max-time 10 https://ifconfig.me 2>/dev/null || echo "no egress ip"
REMOTE
```

判定：

- 镜像仓库返回 `200/401` 都算可达（401 是 registry 正常行为）；`000`/超时说明服务器不能出公网 → 让用户改走离线部署。
- chart 仓库 `index.yaml` 返回 200 才可用；404 时要用户提供可用的 `--chart-url`。
- files 资源包地址会由 `lts-deploy-base` 在执行前单独校验（带签名，可能过期）。

## 二、仓库克隆

### 2.1 目标目录约定

| 仓库 | 目标目录 | 原因 |
|---|---|---|
| one-ansible | `/data/one-ansible` | `setup.sh` 把自己的目录挂载为容器内 `/data/one-ansible`，后续所有命令按这个路径硬编码 |
| gitee-ansible | `/data/gitee-ansible` | 同一容器把它挂载为 `/data/gitee-ansible`，应用 playbook 都在这里执行 |

**两个仓库必须在执行 `setup.sh` 之前就位**：容器在创建时固定挂载，之后再 clone 需要重建容器。

### 2.2 校验仓库可达与分支存在（本机或目标服务器都行）

```bash
git ls-remote --heads <one-ansible-repo> <branch>     # 输出一行 hash 即存在
git ls-remote --heads <gitee-ansible-repo> <branch>
```

失败处理：

- 需要认证时，优先用 SSH 形式仓库地址 + 目标服务器已有部署密钥；否则提供 HTTPS 用户名/令牌（写入 `secrets.env`，不要出现在命令行历史与对话里）。
- 分支不存在时让用户确认真实分支名，不要自行切到默认分支。

### 2.3 克隆（幂等）

```bash
lts_ssh 20-online-clone "克隆/更新两个仓库" <<'REMOTE'
set -euo pipefail
BRANCH="<branch>"
clone_or_update() {
  local repo="$1" dir="$2"
  if [ -d "$dir/.git" ]; then
    echo "[update] $dir"
    git -C "$dir" remote set-url origin "$repo"
    git -C "$dir" fetch --prune origin "$BRANCH"
    local dirty
    dirty=$(git -C "$dir" status --porcelain | head -20 || true)
    if [ -n "$dirty" ]; then echo "[WARN] $dir 有本地改动，未强制覆盖："; echo "$dirty"; return 2; fi
    git -C "$dir" checkout -B "$BRANCH" "origin/$BRANCH"
  elif [ -e "$dir" ]; then
    echo "[BLOCK] $dir 已存在但不是 git 仓库，请人工确认后再处理"; return 3
  else
    echo "[clone] $repo -> $dir"
    git clone --branch "$BRANCH" "$repo" "$dir"
  fi
}
mkdir -p /data
clone_or_update "<one-ansible-repo>"   /data/one-ansible
clone_or_update "<gitee-ansible-repo>" /data/gitee-ansible
echo "== result =="
for d in /data/one-ansible /data/gitee-ansible; do
  echo "$d -> $(git -C "$d" rev-parse --abbrev-ref HEAD) $(git -C "$d" log -1 --format='%h %ci %s')"
done
REMOTE
```

返回码含义：`2` = 仓库有本地改动（默认不覆盖，先问用户）；`3` = 目录已存在但不是 git 仓库（可能是旧的手工副本，先问用户是否替换）。

### 2.4 权限与挂载可见性

```bash
lts_ssh_run 20-online-clone "权限与挂载可见性" 'ls -ld /data /data/one-ansible /data/gitee-ansible; du -sh /data/one-ansible /data/gitee-ansible'
```

必须是 root 可读写（后续容器以 root 运行）。`du` 用于确认磁盘容量充足。

## 三、交给基础环境阶段

完成后：

1. 在 `state.json` 记录 `{"prepared": "online", "repos": {"one": "/data/one-ansible", "gitee": "/data/gitee-ansible", "branch": "<branch>", "head": "<sha>"}}`。
2. 加载 `lts-deploy-base` 执行 `setup.sh --type online`。

## 四、在线模式的固有限制（提前告知用户）

| 限制 | 影响 | 处理 |
|---|---|---|
| `setup.sh` 的 `files_package_url` 是带签名的临时地址 | 签名过期后下载到的是错误页，`tar` 解压失败 | 执行前由 `lts-deploy-base` 校验；失效就让用户换 URL 或改离线 |
| K8s 组件镜像来自 `docker-hub.gitee.work` | 该仓库不可达/需鉴权时 containerd 拉不到镜像 | 预检 `curl -I .../v2/`；需要鉴权时让用户提供代理仓库地址用 `--registry-url` 覆盖 |
| chart 仓库来自 `osc.gitee.work` | 监控等组件 helm install 失败 | 用 `--chart-url` 覆盖为客户内网 chart 仓库 |
| 在线模式仍会安装本地 yum 离线源 | 需要 `files/yum-repo` 与目标 OS/架构匹配 | 系统不在支持列表时会报 `Cannot match offline repo dir` |
