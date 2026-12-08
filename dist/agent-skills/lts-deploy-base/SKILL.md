---
name: "lts-deploy-base"
description: "one-ansible 基础环境执行与门禁技能。当部署制品已就位（在线已 clone 仓库、离线已解压安装包）时加载；负责按部署类型执行 setup.sh、跟踪长任务日志、补装可选组件、验证节点与系统 Pod，并给出\"基础环境是否可继续部署应用\"的结论。"
compatibility: "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
metadata:
  version: "1.1.0"
  homepage: "https://github.com/kwaisu/lts-deploy"
  tags: "deployment,ansible,gitee,lts"
---

# 基础环境部署（one-ansible）与门禁

目标：把目标服务器变成可部署 Gitee 产品的基础环境——K8s 集群、containerd、镜像仓库、chart 仓库、NFS/local-storage、监控、以及真正执行后续 playbook 的 `ansible_deploy` 容器。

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

- 本阶段日志名：`30-base-setup.log`、`31-base-verify.log`
- **远端命令一律用 `lts_ssh`（heredoc）/`lts_ssh_run`（单行）**，不要直接写 `"${SSH[@]}"`；本地命令用 `run_log`。
- 双份持续落盘：远端 `$RLOG_DIR/<日志名>.log` 与本机 `logs/<日志名>.log` 都是追加写、边执行边写；SSH 断开后远端日志仍保留，可重新登录查看。
- 说明里不要出现密码、license、仓库令牌；长任务（下载/解压/playbook）仍用远端 `setsid nohup` + 轮询 `log_line POLL`。
- 阶段结束写 `log_line SUMMARY "<一句话结论，含通过/失败项数量>"`；失败写 `log_line FAIL "<阶段>: <一行原因>（logs/<文件>.log）"`。

## 一、执行前检查（务必逐条）

```bash
lts_ssh 30-base-setup "执行前检查" <<'REMOTE'
set -uo pipefail
cd /data/one-ansible || { echo "NO /data/one-ansible"; exit 1; }
echo "== branch =="; git rev-parse --abbrev-ref HEAD; git log -1 --format='%h %ci %s'
echo "== setup.sh =="; ls -l setup.sh
echo "== files dir (offline 必须) =="; ls -d files 2>/dev/null && du -sh files 2>/dev/null || echo "NO files"
echo "== gitee-ansible =="; ls -d /data/gitee-ansible 2>/dev/null || echo "NO /data/gitee-ansible"
echo "== existing cluster =="; kubectl get node 2>/dev/null || echo "NO CLUSTER"
echo "== ansible container =="; nerdctl ps -a --format '{{.Names}} {{.Status}}' 2>/dev/null | grep ansible_deploy || echo "NO ansible_deploy"
REMOTE
```

判定：

| 检查 | 在线 | 离线 | 不满足时 |
|---|---|---|---|
| 仓库位置 | `/data/one-ansible`（与容器挂载路径一致） | 同 | 先执行制品准备技能 |
| 分支 | plan 指定的 branch | 随包，不校验 | 报告实际分支 |
| `files/` | 由 setup.sh 自动下载（见下） | **必须已存在且非空** | 离线包未解压完整，回 `lts-deploy-offline` 自检 |
| `/data/gitee-ansible` | 必须已 clone（容器启动时挂载，后补需重建容器） | 必须已解压 | 先准备制品 |
| 已有 Ready 集群 | 有则**跳过 K8s 安装**；若是别的业务集群，先问用户 | 同 | 绝不重复 `setup.sh` 重建集群 |

> ⚠️ `setup.sh` 会 `cp hosts_auto.example hosts.example` 覆盖 inventory。**不要事先手工改 `hosts.example`**，需要自定义分组时改 `hosts_auto.example` 或部署完再手工跑 playbook。

## 二、执行 setup.sh

### 2.1 参数规则（以脚本为准）

只使用脚本真实接受的参数：

```bash
-p|--password  --type  --ha  --chrony  --nfs  --monitor  --localstorage  --journal  --apm  --gitee
--master-ip  --node-ip  --kubectl-ip  --nfs-ip  --repo-ip  --registry-ip  --other-master-ip  --registry-url  --chart-url
```

**绝对不要传** `--install_istio`、`--install_helm`、`--install_nfs_client`、`--basicapp`：getopt 白名单里没有（或没有 case 分支），脚本会打印帮助并 **`exit 0`，什么都不部署**，看起来"成功"其实是空转。

`--type` 只认小写 `online`；其他任何值都会静默按 `offline` 走。`--registry-url` 只在 online 生效；offline 的镜像仓库地址由 `--registry-ip` 决定（写入 `runtime_registry_server=<ip>:5000`）。

### 2.2 在线部署

先验证 files 资源包可下载（脚本里 `files_package_url` 带签名，可能已过期）：

```bash
lts_ssh 30-base-setup "在线：执行前检查" <<'REMOTE'
cd /data/one-ansible
url=$(grep -m1 '^files_package_url=' setup.sh | cut -d'"' -f2)
echo "URL=$url"
curl -sSI --max-time 20 "$url" | head -3
REMOTE
```

返回 `403/404` 或非 200 时：**不要继续**，让用户提供有效的新 URL（需改 `setup.sh` 的 `files_package_url` 或手工下载解压成 `./files`），或改走离线部署。

执行（长任务，远端后台 + 日志）：

```bash
RUN_ID=<run-id>; LOG_DIR=/data/lts-deploy/logs/$RUN_ID
lts_ssh_run 30-base-setup "在线：后台执行 setup.sh" "mkdir -p '$LOG_DIR' && cd /data/one-ansible && \
  setsid nohup bash setup.sh -p '<ssh_pass>' --type online --ha <true|false> \
    --master-ip <masterIp> [--node-ip <ip1,ip2>] [--other-master-ip <ip1,ip2>] \
    [--registry-url <registryUrl>] [--chart-url <chartUrl>] \
    [--nfs true|false] [--monitor true|false] [--localstorage true|false] [--journal true|false] \
  > '$LOG_DIR/30-base-setup.log' 2>&1 < /dev/null & echo started \$!"
```

在线模式的隐式依赖：`docker-hub.gitee.work`（镜像）、`osc.gitee.work`（chart）、files 包 URL、NTP。任一不可达都会在对应阶段失败；失败信息见 `/data/one-ansible/log/ansible.log` 与 `$LOG_DIR/30-base-setup.log`。

### 2.3 离线部署

解压与自检在 `lts-deploy-offline` 完成；这里只确认关键目录：

```bash
lts_ssh 30-base-setup "离线：执行前自检" <<'REMOTE'
set -uo pipefail
arch=$([ "$(uname -m)" = x86_64 ] && echo x86 || echo arm64)
for p in \
  "/data/one-ansible/files/ansible/$arch" \
  "/data/one-ansible/files/containerd/$arch" \
  "/data/one-ansible/files/kubernetes/$arch" \
  "/data/one-ansible/files/yum-repo" \
  "/data/docker-registry/docker/registry/v2/repositories" \
  "/data/chartmuseum" ; do
  [ -e "$p" ] && echo "OK   $p" || echo "MISS $p"
done
REMOTE
```

`/data/docker-registry/.../repositories` 为空、`/data/chartmuseum` 无 `*.tgz` 时**不要执行 setup.sh**：离线模式的 K8s 镜像与 chart 完全依赖这两处预置内容，缺失会导致集群起来了但所有 Pod `ImagePullBackOff`、helm 找不到 chart。

执行：

```bash
lts_ssh_run 30-base-setup "离线：后台执行 setup.sh" "mkdir -p '$LOG_DIR' && cd /data/one-ansible && \
  setsid nohup bash setup.sh -p '<ssh_pass>' --type offline --ha <true|false> \
    --master-ip <masterIp> [--node-ip <ip1,ip2>] [--other-master-ip <ip1,ip2>] \
    [--registry-ip <ip>] [--nfs-ip <ip>] [--repo-ip <ip>] \
    [--nfs true|false] [--monitor true|false] [--localstorage true|false] [--journal true|false] \
  > '$LOG_DIR/30-base-setup.log' 2>&1 < /dev/null & echo started \$!"
```

### 2.4 跟踪进度

setup.sh 的阶段会依次输出 `[INFO] ... [doing]/[ok]`。轮询：

```bash
# 本机时间线也记一条，用户 tail deploy.log 就能看到进展
log_line START "one-ansible setup.sh（<online|offline>，密码已隐藏）"
"${SSH[@]}" "tail -n 30 '$LOG_DIR/30-base-setup.log'; \
  pgrep -f 'setup.sh|ansible-playbook' >/dev/null && echo STATE=RUNNING || echo STATE=FINISHED"
log_line POLL "$("${SSH[@]}" "tail -n 1 '$LOG_DIR/30-base-setup.log'" 2>/dev/null | tail -1)"
```

结束后把远端完整日志拉回本机（同时写时间线结论）：

```bash
"${SSH[@]}" "cat '$LOG_DIR/30-base-setup.log'" | tee -a "$RUN/logs/30-base-setup.log"
log_line END "rc=$? one-ansible setup.sh"
```

失败时先 `tail -n 120 "$RUN/logs/30-base-setup.log"` 与远端 `log/ansible.log` 定位，`log_line FAIL` 写清阶段与原因。

- 单机 POC 约 20~40 分钟，离线略快（无下载），多节点/HA 更久。
- 看到 `[ERROR]`、`FAILED!`、`fatal:` 立即停止轮询并读上下文；`exit 0` 但日志停在很前面，排查是否误传了禁用参数（见 2.1）。
- 超时/断连不影响远端任务（`setsid+nohup`），重新连上继续 tail 即可。

## 三、可选组件（按需补装）

setup.sh 不安装 istio（默认 false 且无法从命令行开启），也建议不要为了补组件重跑 setup.sh（会重建 `hosts.example`）。用容器直接跑对应 playbook：

```bash
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./runtime-istio.yml"        # istio
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./app-k8s-monitor.yml"      # 监控
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./app-k8s-journal.yml"      # 日志（需先有数据库）
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./storage-local.yml"        # local-path
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./storage-nfs.yml"          # NFS
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./pre-install-check.yml"    # 主机名/资源预检
```

是否装 istio 由产品需求决定：`gitee-access-gateway` 是 nginx 网关，**默认不依赖 istio**；只有启用 VirtualService（`vs_enable=true`）或客户要求 Istio 入口时才需要。要装就单独确认，因为 istio 安装会先卸载并删除 `istio-system`。

## 四、基础环境验收（门禁）

```bash
lts_ssh 30-base-setup "基础环境验收" <<'REMOTE'
set -uo pipefail
echo "== nodes =="; kubectl get node -o wide
echo "== abnormal pods =="; kubectl get pods -A | egrep -v 'Running|Completed|NAME' || echo NONE
echo "== sc =="; kubectl get sc
echo "== helm repos =="; helm repo list 2>/dev/null || true
echo "== ansible =="; nerdctl ps --format '{{.Names}} {{.Status}}' | grep ansible_deploy || echo "NO ansible_deploy"
nerdctl exec ansible_deploy ansible --version 2>/dev/null | head -2 || true
echo "== chartmuseum =="; curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:32080/health || true
echo "== registry =="; systemctl is-active docker-registry.service 2>/dev/null || true
REG_USER=$(grep -m1 '^runtime_registry_username:' /data/one-ansible/group_vars/all.yml | awk '{print $2}')
REG_PASS=$(grep -m1 '^runtime_registry_password:' /data/one-ansible/group_vars/all.yml | awk '{print $2}')
curl -sk -o /dev/null -w 'registry_http=%{http_code}\n' -u "$REG_USER:$REG_PASS" https://hub.gitee.local:5000/v2/ || true
REMOTE
```

通过标准（全部满足才允许进入应用部署）：

| 项 | 标准 |
|---|---|
| 节点 | plan 里的所有节点 `Ready` |
| 系统 Pod | 全集群无 `CrashLoopBackOff/ImagePullBackOff/Pending`（长期 Job 的 `Completed` 除外） |
| StorageClass | `managed-nfs-storage`、`local-path` 至少各一个可用（与 `deploy-config.yml` 的 `STORAGECLASS` 对应） |
| 镜像仓库 | 离线：`docker-registry.service` active 且 `curl -sk -u "$REG_USER:$REG_PASS" https://hub.gitee.local:5000/v2/_catalog` 有仓库（账号从 one-ansible `group_vars/all.yml` 的 `runtime_registry_username/password` 读取，不硬编码）；在线：可拉公网镜像 |
| chart 仓库 | `helm repo list` 含 `local-chartmuseum`（离线）或 `osc-nexus`（在线）；离线 `:32080/health` 返回 200 |
| ansible 容器 | `ansible_deploy` 为 Up，容器内 `ansible --version` 正常，`/data/gitee-ansible` 可见 |

验收通过后：把 `state.json` 的 `stage` 置为 `base-ready`，并向用户汇报"节点 x/x Ready、系统 Pod 0 异常、registry/chart/ansible 正常"。

## 五、失败处理

| 阶段/报错 | 处理 |
|---|---|
| `The "files" directory is missing or empty` | 离线包未解压或解压到了错误目录；回 `lts-deploy-offline` 重新解压到 `/data` |
| `Failed to download files package` / `tar: not in gzip format` | 在线 files 包 URL 失效（返回 HTML 错误页）；换 URL 或走离线 |
| `Cannot match offline repo dir` | 目标系统/架构不在 `detect-repo-dir.sh` 映射内；确认 OS 版本，必要时换支持的 OS 或补 yum 源目录 |
| `kubeadm` 阶段失败 | 看 `/data/one-ansible/log/ansible.log`；常见为端口占用、swap 未关、hostname 重复、网络插件镜像拉取失败 |
| Pod 全部 `ImagePullBackOff`（离线） | `/data/docker-registry` 未预置镜像；补镜像后 `systemctl restart docker-registry.service` |
| `helm install` 报 `chart not found`（离线） | `/data/chartmuseum/*.tgz` 未重建索引；按 `lts-deploy-offline` 的上传步骤处理 |
| ansible 容器起不来 | `nerdctl logs ansible_deploy`；确认镜像 `ansible:7.0.0-amd64/arm64` 已 load；必要时 `nerdctl rm -f ansible_deploy` 后重跑 setup.sh 的容器阶段 |
| 中途中止后重跑 | 可重跑 setup.sh，但已有 Ready 节点会跳过 K8s 重建；**集群半残**时脚本不会自愈，需人工判断是否 `kubeadm reset` |
