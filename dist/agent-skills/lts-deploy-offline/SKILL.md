---
name: "lts-deploy-offline"
description: "离线部署的制品准备与生效技能。当部署类型为 offline 时加载；负责在目标服务器下载并校验三个离线包（one-ansible 综合包、gitee-ansible playbook 包、gitee-ansible 制品包）、解压到 /data 并自检，以及在基础环境部署完成后让制品生效（重启 ansible 容器、重建 chart 索引、重启镜像仓库）。"
compatibility: "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
metadata:
  version: "1.1.0"
  homepage: "https://github.com/kwaisu/lts-deploy"
  tags: "deployment,ansible,gitee,lts"
---

# 离线部署：安装包下载、解压与生效

离线部署没有 git clone，也没有公网仓库。代码、镜像、chart 全部来自三个离线包：

| 包 | 典型文件名 | 内容 | 解压后位置 |
|---|---|---|---|
| one-ansible 综合包 | `one-ansible-offline-*.tar.gz`（约 8G） | one-ansible 仓库 + `files/`（containerd/k8s/ansible 镜像/yum 源）+ 预置 `docker-registry/`、`chartmuseum/` | `/data/one-ansible`、`/data/docker-registry`、`/data/chartmuseum` |
| gitee-ansible playbook 包 | `gitee-ansible-playbook-*.tar.gz` | gitee-ansible 仓库（playbook/roles/group_vars） | `/data/gitee-ansible` |
| gitee-ansible 制品包 | `gitee-ansible-artifacts-*.tar.gz` | 产品镜像与 chart，追加写入本地 registry 与 chartmuseum | 覆盖/追加 `/data/docker-registry`、`/data/chartmuseum` |

**顺序很重要**：三个包都解压完、且 `/data/gitee-ansible` 已就位，再执行 one-ansible 的 `setup.sh`——`ansible_deploy` 容器创建时就把 `/data/gitee-ansible` 挂载进去，之后再补需要重建容器。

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

- 本阶段日志名：`20-offline-download.log`、`21-offline-extract.log`、`22-offline-artifacts.log`（第三节收尾）
- **远端命令一律用 `lts_ssh`（heredoc）/`lts_ssh_run`（单行）**，不要直接写 `"${SSH[@]}"`；本地命令用 `run_log`。
- 双份持续落盘：远端 `$RLOG_DIR/<日志名>.log` 与本机 `logs/<日志名>.log` 都是追加写、边执行边写；SSH 断开后远端日志仍保留，可重新登录查看。
- 说明里不要出现密码、license、仓库令牌；长任务（下载/解压/playbook）仍用远端 `setsid nohup` + 轮询 `log_line POLL`。
- 阶段结束写 `log_line SUMMARY "<一句话结论，含通过/失败项数量>"`；失败写 `log_line FAIL "<阶段>: <一行原因>（logs/<文件>.log）"`。

## A. 下载与校验

### A.1 下载

```bash
RUN_ID=<run-id>; PKG_DIR=/data/.lts-deploy/pkg
lts_ssh_run 20-offline-download "下载离线包" "mkdir -p '$PKG_DIR'"

# 逐个下载，支持断点续传；离线包已在服务器上时跳过（hasLocalPackage=true）
lts_ssh_run 20-offline-download "下载离线包" "cd '$PKG_DIR' && wget -c -O one-ansible-offline.tar.gz '<onePackageUrl>'"
lts_ssh_run 20-offline-download "下载离线包" "cd '$PKG_DIR' && wget -c -O gitee-ansible-playbook.tar.gz '<giteePlaybookUrl>'"
lts_ssh_run 20-offline-download "下载离线包" "cd '$PKG_DIR' && wget -c -O gitee-ansible-artifacts.tar.gz '<giteeArtifactsUrl>'"
```

下载前先探活，避免下载一个 404 页面：

```bash
lts_ssh_run 20-offline-download "下载离线包" "for u in '<onePackageUrl>' '<giteePlaybookUrl>' '<giteeArtifactsUrl>'; do \
  echo -n \"\$u -> \"; curl -sSIL --max-time 20 \"\$u\" | awk '/^HTTP/{code=\$2} /[Cc]ontent-[Ll]ength:/{len=\$2} END{print code, len}'; done"
```

`200` 且 `Content-Length` 合理（综合包 GB 级）才下载；`403/404` 或长度只有几 KB → 地址错误或需要鉴权，回用户要新地址。

### A.2 校验

```bash
lts_ssh_run 20-offline-download "校验离线包" "cd '$PKG_DIR' && sha256sum *.tar.gz && ls -lh"
```

与用户提供的 `checksums` 对比；没有提供校验和时，至少确认三个包大小差异明显（综合包 GB 级 > 制品包 > playbook 包 MB 级），且 `file` 显示 gzip：

```bash
lts_ssh_run 20-offline-download "校验离线包" "cd '$PKG_DIR' && for f in *.tar.gz; do echo -n \"\$f: \"; file -b \"\$f\"; done"
```

`file` 显示 `HTML document` 说明下载到了错误页；`gzip compressed data` 才继续。

## B. 解压与自检

### B.1 看包头再解压

不同批次离线包的顶层目录可能不同（`one-ansible/`、`gitee-ansible/`、`docker-registry/`、`chartmuseum/` 或带版本号前缀）。先看：

```bash
lts_ssh_run 20-offline-download "查看离线包结构" "cd '$PKG_DIR' && tar tzf one-ansible-offline.tar.gz | head -15"
lts_ssh_run 20-offline-download "查看离线包结构" "cd '$PKG_DIR' && tar tzf gitee-ansible-playbook.tar.gz | head -10"
lts_ssh_run 20-offline-download "查看离线包结构" "cd '$PKG_DIR' && tar tzf gitee-ansible-artifacts.tar.gz | head -10"
```

### B.2 解压到 /data

```bash
lts_ssh_run 20-offline-download "解压离线包到 /data" "set -e; mkdir -p /data; cd '$PKG_DIR'
  tar xzf one-ansible-offline.tar.gz      -C /data
  tar xzf gitee-ansible-playbook.tar.gz   -C /data
  tar xzf gitee-ansible-artifacts.tar.gz  -C /data
  sync"
```

解压耗时较长（综合包 8G），用后台 + 日志方式执行并轮询：

```bash
LOG_DIR=/data/lts-deploy/logs/$RUN_ID
lts_ssh_run 20-offline-download "解压离线包到 /data" "mkdir -p '$LOG_DIR' && cd '$PKG_DIR' && setsid nohup bash -c '
  tar xzf one-ansible-offline.tar.gz -C /data &&
  tar xzf gitee-ansible-playbook.tar.gz -C /data &&
  tar xzf gitee-ansible-artifacts.tar.gz -C /data
' > '$LOG_DIR/21-offline-extract.log' 2>&1 < /dev/null & echo started"
```

轮询：`tar` 进程消失 + 日志无 `tar: ` 报错 + 目录自检通过 = 完成。

### B.3 解压后自检（缺任何一项都不要进入基础环境阶段）

```bash
lts_ssh 20-offline-download "解压后自检" <<'REMOTE'
set -uo pipefail
arch=$([ "$(uname -m)" = x86_64 ] && echo x86 || echo arm64)
check() { [ -e "$1" ] && echo "OK   $1" || echo "MISS $1"; }
check /data/one-ansible/setup.sh
check /data/one-ansible/files
check /data/one-ansible/files/ansible/$arch
check /data/one-ansible/files/containerd/$arch/containerd-1.7.6.tgz
check /data/one-ansible/files/kubernetes/$arch/kubernetes-v1.26.tgz
check /data/one-ansible/files/yum-repo
check /data/one-ansible/roles/helm/files
check /data/one-ansible/roles/istio/files
check /data/gitee-ansible/deploy_onekey.sh
check /data/gitee-ansible/group_vars/all/deploy-config.yml
echo "== registry =="; ls /data/docker-registry/docker/registry/v2/repositories 2>/dev/null | head -5 || echo "MISS /data/docker-registry/.../repositories"
echo "== charts =="; ls /data/chartmuseum/*.tgz 2>/dev/null | wc -l
echo "== disk =="; df -h /data | tail -1
REMOTE
```

必须通过：

- `/data/one-ansible/files` 存在且非空（否则 `setup.sh` 直接报 `The "files" directory is missing or empty`）。
- `/data/gitee-ansible` 存在（否则容器挂载成空目录，应用部署时找不到 playbook）。
- `/data/docker-registry/docker/registry/v2/repositories` 非空（否则集群起来后所有 Pod `ImagePullBackOff`，且 `setup.sh` 不会报错）。
- `/data/chartmuseum/*.tgz` 数量 > 0（否则 helm `chart not found`）。

任一项缺失：停下来，把缺失项和"需要交付方补哪个包"告诉用户；不要用 `setup.sh` 去"试着装一下"。

完成后把 `state.json` 记录 `{"prepared": "offline", "pkgDir": "...", "registries": {"images": "...", "charts": "<n>"}}`，然后加载 `lts-deploy-base` 执行 `setup.sh --type offline`。

## C. 基础环境完成后的离线收尾（base-ready 之后、应用部署之前）

离线包的镜像与 chart 是**追加写入**存储目录的，必须让仓库服务重新加载才可见。

### C.1 重启 ansible 容器（让容器看到解压后的 gitee-ansible）

```bash
lts_ssh_run 20-offline-download "重启 ansible 容器" "nerdctl restart ansible_deploy && sleep 3 && nerdctl exec ansible_deploy ls /data/gitee-ansible | head -5"
```

`ls` 看不到 `deploy_onekey.sh` 时：容器挂载点错误，需要 `nerdctl rm -f ansible_deploy` 后重新执行 one-ansible 的容器阶段（或重跑 setup.sh）。

### C.2 重建 chartmuseum 索引

```bash
lts_ssh 20-offline-download "重建 chartmuseum 索引" <<'REMOTE'
set -uo pipefail
cd /data
if ! ls chartmuseum/*.tgz >/dev/null 2>&1; then echo "no charts in /data/chartmuseum"; exit 0; fi
rm -rf chart_tmp && mkdir chart_tmp && mv chartmuseum/*.tgz chart_tmp/
chartmuseum_url=$(helm repo list 2>/dev/null | grep local-chartmuseum | awk '{print $2}')
echo "chartmuseum_url=$chartmuseum_url"
[ -n "$chartmuseum_url" ] || { echo "helm repo local-chartmuseum 未配置"; exit 1; }
ok=0; fail=0
for chart in chart_tmp/*.tgz; do
  resp=$(curl -sS --data-binary "@$chart" "$chartmuseum_url/api/charts" || true)
  case "$resp" in *'"saved":true'*) ok=$((ok+1));; *) fail=$((fail+1)); echo "FAIL $chart -> $resp";; esac
done
echo "uploaded ok=$ok fail=$fail"
REMOTE
```

`fail > 0` 时不要继续：chart 上传失败会导致对应产品 `helm install` 找不到 chart。检查 chartmuseum Pod、`helm repo list` 的地址是否可达。

### C.3 重启镜像仓库

```bash
lts_ssh_run 20-offline-download "重启镜像仓库" "systemctl restart docker-registry.service; sleep 2; systemctl is-active docker-registry.service"
```

### C.4 抽查一个镜像与一个 chart

```bash
lts_ssh 20-offline-download "抽查镜像与 chart" <<'REMOTE'
set -uo pipefail
reg=$(grep -m1 '^runtime_registry_server:' /data/one-ansible/group_vars/all.yml | awk '{print $2}')
[ "$reg" = "docker-hub.gitee.work" ] && reg="hub.gitee.local:5000"
echo "registry=$reg"
curl -sk -u "${REG_USER:-gitee}:${REG_PASS:?从 one-ansible group_vars/all.yml 读 runtime_registry_password}" "https://$reg/v2/_catalog" | head -c 300; echo
chartmuseum_url=$(helm repo list 2>/dev/null | grep local-chartmuseum | awk '{print $2}')
curl -s "$chartmuseum_url/api/charts" | head -c 300; echo
REMOTE
```

两个接口都能返回 JSON 列表（非空）后，离线制品才算真正生效，可以进入 `lts-deploy-apps`。

## D. 常见失败

| 现象 | 原因 | 处理 |
|---|---|---|
| `tar: This does not look like a tar archive` | 下载到了 403/404 页面 | 换地址重新下载，确认 `file` 是 gzip |
| 解压后多了一层版本目录（如 `/data/one-ansible-7.2.0/`） | 离线包顶层目录带版本号 | 用 `mv` 改成 `/data/one-ansible`（或 `ln -s`），否则 setup.sh 找不到 `files` 与挂载路径 |
| `repositories` 目录为空 | 综合包不含预置镜像，或制品包没解压 | 让交付方补镜像包；不要继续执行 setup.sh |
| chartmuseum 上传全部失败 | chartmuseum Pod 未就绪、地址错、`/data/chartmuseum` 不在 PVC 上 | 先查 Pod 与 `helm repo list`，确认 chart 目录是 chartmuseum 实际挂载的目录 |
| 重启后 registry 容器起不来 | `/data/docker-registry` 权限/空间问题 | `nerdctl logs`/`journalctl -u docker-registry`；确认 `/data` 余量 |
