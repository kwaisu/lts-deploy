---
name: "lts-deploy-apps"
description: "gitee-ansible 应用产品部署技能。当基础环境已通过门禁、需要按用户选择的应用清单部署 Gitee 产品时加载；负责写 inventory、改 deploy-config.yml、按依赖顺序执行 license/命名空间/网关/gitee-one/demo/各产品 playbook，并在每个应用后检查 Pod 与 Helm 状态。"
compatibility: "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
metadata:
  version: "1.1.0"
  homepage: "https://github.com/kwaisu/lts-deploy"
  tags: "deployment,ansible,gitee,lts"
---

# 应用产品部署（gitee-ansible）

所有 playbook 都在 `ansible_deploy` 容器内、工作目录 `/data/gitee-ansible` 执行。每次执行都用 `run_log` 包裹，日志写到 `logs/<阶段>.log`，并在 `deploy.log` 留 START/END：

```bash
export RUN="$PWD/.lts-deploy/<run-id>"
lts_ssh_run 41-license "部署 license" "nerdctl exec -w /data/gitee-ansible -i ansible_deploy /bin/sh -c 'ansible-playbook gitee-license.yml'"

# 每个应用一个日志名：42-namespace / 43-gateway / 44-one / 45-demo / 46-<app>
lts_ssh_run 44-one "部署 gitee-one" "nerdctl exec -w /data/gitee-ansible -i ansible_deploy /bin/sh -c 'ansible-playbook gitee-one.yml -e namespace=<ns> -e host=<domain>'"
log_line SUMMARY "44-one：<x>/<y> Pod Running，helm release deployed"
```

playbook 超过 1 分钟时改远端后台执行（`setsid nohup ... > /data/lts-deploy/logs/<run-id>/44-one.log`），轮询 `log_line POLL`，结束后把远端日志 `tee -a "$RUN/logs/44-one.log"` 拉回本地。

```bash
nerdctl exec -w /data/gitee-ansible -i ansible_deploy /bin/sh -c "ansible-playbook <playbook>.yml -e namespace=<ns> -e host=<domain>"
```

本技能里的命令都通过 `ssh ... 'bash -s'` 在目标服务器执行，每次调用是独立的 shell。为了少打字，可以在**同一条远端脚本里**先定义函数再用：

```bash
lts_ssh 40-apps-config "示例：同一条远端脚本内定义 ap() 并执行" <<'REMOTE'
set -euo pipefail
NS=gitee; DOMAIN=poc.gitee.work
ap() { nerdctl exec -w /data/gitee-ansible -i ansible_deploy /bin/sh -c "ansible-playbook $*"; }
ap gitee-ns.yml -e namespace=$NS -e host=$DOMAIN
REMOTE
```

不要在本机定义 `ap()` 后跨调用使用——函数不会保留到下一次 SSH。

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

- 本阶段日志名：`40-apps-config.log`、`41-license.log`、`42-namespace.log`、`43-gateway.log`、`44-one.log`、`45-demo.log`、`46-<app>.log`
- **远端命令一律用 `lts_ssh`（heredoc）/`lts_ssh_run`（单行）**，不要直接写 `"${SSH[@]}"`；本地命令用 `run_log`。
- 双份持续落盘：远端 `$RLOG_DIR/<日志名>.log` 与本机 `logs/<日志名>.log` 都是追加写、边执行边写；SSH 断开后远端日志仍保留，可重新登录查看。
- 说明里不要出现密码、license、仓库令牌；长任务（下载/解压/playbook）仍用远端 `setsid nohup` + 轮询 `log_line POLL`。
- 阶段结束写 `log_line SUMMARY "<一句话结论，含通过/失败项数量>"`；失败写 `log_line FAIL "<阶段>: <一行原因>（logs/<文件>.log）"`。

## 一、铁律（先读，违反必出错）

1. **必须显式 `-e namespace=... -e host=...`**。每个 playbook 都有 `vars_prompt`，非交互执行没有 `-e` 会卡住或失败；`-e` 的优先级最高，会覆盖 prompt。
2. **`host` 是裸域名或 IP，不带 `http://`、不带端口**。模板自己拼协议与端口（`domain_port` 默认 80），传 `http://x` 会渲染出 `http://http://x`，全线 502。
3. **`gitee-one` 是硬前置**，必须先部署并等 Pod 全部 Running，再做 demo 初始化和其他产品。
4. **重跑 = 删除重装**：`install: yes` 时 `helm-install-application` 会先 `helm delete` 再 `helm install`，对应产品会中断服务。只想改配置时先把 `install: no`（走 `helm upgrade`）。
5. **这些 playbook 不要调用**：`gitee-all.yml`（引用 4 个不存在的 role，必然失败）、`gitee-apps.yml`（one 已内含，单独跑重复部署）、`gitee-sca.yml`（缺 `sca_install` 变量会失败）、`gitee-certificate-management.yml`（仓库自己标注已废弃）、`gitee-file-server.yml` / `gitee-gid-demo-init.yml`（已被 pipe / gid 的 role 依赖自动串联）。
6. `gitee-sense` 的模板硬编码 `.gitee.svc`，**只有命名空间为 `gitee` 时可用**；其他命名空间不要选它。
7. **执行任何 playbook 前，先确认 `/data/gitee-ansible/hosts.example` 的 `[kubectl]` 与 `[license_server]` 已是 master IP 且 `ansible ... kubectl -m ping` 通过**（见第二节），否则会出现"连到错误机器/连接超时/vars 取不到"的连锁失败。

## 二、inventory：把 `[kubectl]` 与 `[license_server]` 改成 master IP

**这一步是应用部署的前置条件，不做或填错，后面所有 playbook 都连不上目标机器。**

gitee-ansible 的 `ansible.cfg` 固定 `inventory = hosts.example`（文件名带 s），而所有产品 playbook 的 `hosts` 都是 `kubectl`，`gitee-license.yml` 的 `hosts` 是 `license_server`；连接方式是 `ansible.cfg` 里的 `private_key_file=/root/.ssh/id_rsa_osc_ansible`（one-ansible 的 `ssh-access.yml` 已生成并挂进容器）。所以：

- `[kubectl]` 必须填 **master 机器 IP**（kubectl 所在机器，一般是首个 master）；
- `[license_server]` 默认也填 **同一个 master IP**；license 单独部署在别的机器时填那台机器的 IP。

### 2.1 先看现状

```bash
lts_ssh_run 40-apps-config "查看 inventory" "cd /data/gitee-ansible && grep -n -A3 '^\[kubectl\]\|^\[license_server\]' hosts.example"
```

正常应该看到 `[kubectl]` 和 `[license_server]` 段里各有一行 IP（模板默认是注释掉的 `;192.168.48.94`）。

### 2.2 备份并原地修改（只动这两个组，保留其它组）

不要整文件覆盖：文件里还有 `[middleware.*]`、`[pipe-tekton]`、`[ide-workspace]`、`[gitee-repo]` 等组，HA/生产环境需要它们。用段内替换，保留注释和其它分组：

```bash
lts_ssh 40-apps-config "备份并修改 hosts.example 的 kubectl/license" <<'REMOTE'
set -euo pipefail
cd /data/gitee-ansible
MASTER="<masterIp>"
LICENSE="<licenseServer>"        # 一般等于 MASTER
cp -a hosts.example "hosts.example.bak.$(date +%Y%m%d%H%M%S)"
awk -v k="$MASTER" -v l="$LICENSE" '
  /^\[kubectl\]/        { print; sec="k"; donek=0; next }
  /^\[license_server\]/ { print; sec="l"; donel=0; next }
  /^\[/                 { print; sec=""; next }
  sec=="k" && $0 ~ /^[;#]?[0-9]+(\.[0-9]+){3}([[:space:]]|$)/ { if(!donek++){print k}; next }
  sec=="l" && $0 ~ /^[;#]?[0-9]+(\.[0-9]+){3}([[:space:]]|$)/ { if(!donel++){print l}; next }
  { print }
' hosts.example > hosts.example.new
mv hosts.example.new hosts.example
REMOTE
```

替换后这两个组各只剩一行目标 IP（模板里的示例注释行被替换），其它组原样保留。若两个段里本来没有 IP 行（例如被手工删过），上面命令不会插入，需按 2.4 的兜底写法补。

### 2.3 校验（不通过就不要往下走）

```bash
lts_ssh_run 40-apps-config "校验 inventory 与 master 连通性" "cd /data/gitee-ansible && \
    sed -n '/^\[kubectl\]/,/^\[/p' hosts.example | head -5 && echo '---' && \
    nerdctl exec -w /data/gitee-ansible ansible_deploy ansible-inventory -i hosts.example --graph && echo '---' && \
    nerdctl exec -w /data/gitee-ansible ansible_deploy /bin/sh -c 'ansible -i hosts.example kubectl -m ping'"
```

通过标准：

- `ansible-inventory --graph` 里 `@kubectl:` 与 `@license_server:` 下都是 master IP；
- `ping` 返回 `SUCCESS => {"ping": "pong"}`。

`ping` 失败常见原因：`[kubectl]` 填错 IP、master 上不存在 `/root/.ssh/id_rsa_osc_ansible` 公钥（one-ansible 的 ssh-access 没成功）、容器挂载的 `/root/.ssh` 不对。先修这些，不要继续执行 playbook。

### 2.4 单机 POC 的最简写法（兜底）

如果 `hosts.example` 已被改乱，或段内没有可替换的 IP 行，单机 POC 可以直接写成（HA 不要这样，会丢分组）：

```bash
lts_ssh 40-apps-config "单机 POC：重写 hosts.example" <<'REMOTE'
set -euo pipefail
cd /data/gitee-ansible
cp -a hosts.example "hosts.example.bak.$(date +%Y%m%d%H%M%S)"
cat > hosts.example <<EOF
[kubectl]
<masterIp>

[license_server]
<licenseServer>

[swfs_server]
EOF
REMOTE
```

### 2.5 边界

- `[kubectl]` 填的是 **SSH 可达的 master IP**，不是 `localhost`、不是容器名；playbook 从 `ansible_deploy` 容器 SSH 过去执行 kubectl。
- `[license_server]` 与 `deploy-config.yml` 的 `GITEE_LICENSE_SERVER_HOST` 必须指向同一台机器（下一步会一起改）。
- `[swfs_server]` 用 Minio 时留空；用物理 SeaweedFS 才填。
- 只改 gitee-ansible 的 `hosts.example`。one-ansible 自己那份 `hosts.example` 由 `setup.sh` 每次重新生成，两者不要混用。
- HA / 产品独占节点：`[kubectl]` 仍填首个 master，另按需补 `[middleware.*]`、`[pipe-tekton]`、`[ide-workspace]`、`[gitee-repo]` 等组，并在 `production: true` 下先跑 `node_label_and_taint.yml`。

完成后写时间线：`log_line SUMMARY "40-apps-config：inventory kubectl=<masterIp> license=<licenseServer>，ping 通过"`。

> `hosts.example` 和 `deploy-config.yml` 都是仓库里受版本控制的文件。如果之后重新 clone / `git checkout` 了 `/data/gitee-ansible`，这两处修改会被还原，**必须重做本步和第三步**再执行 playbook。

## 三、`deploy-config.yml` 修改

先备份，再只改与本次部署相关的键：

```bash
lts_ssh_run 40-apps-config "备份 deploy-config.yml" "cd /data/gitee-ansible && cp -a group_vars/all/deploy-config.yml group_vars/all/deploy-config.yml.bak.\$(date +%Y%m%d%H%M%S)"
```

用宿主侧 `sed -i`（容器内也可）精确替换：

```bash
lts_ssh_run 40-apps-config "修改 deploy-config.yml 关键项" "cd /data/gitee-ansible && \
  sed -i 's@^runtime_registry:.*@runtime_registry: <runtimeRegistry>@' group_vars/all/deploy-config.yml && \
  sed -i 's@^chart_registry:.*@chart_registry: <chartRegistry>@' group_vars/all/deploy-config.yml && \
  sed -i 's@^GITEE_LICENSE_SERVER_HOST.*@GITEE_LICENSE_SERVER_HOST: <licenseServer>@' group_vars/all/deploy-config.yml && \
  sed -i 's@^https_enabled:.*@https_enabled: <true|false>@' group_vars/all/deploy-config.yml && \
  sed -i 's@^production:.*@production: <true|false>@' group_vars/all/deploy-config.yml && \
  sed -i 's@^INIT_DEMO_DATA_ENABLE:.*@INIT_DEMO_DATA_ENABLE: <true|false>@' group_vars/all/deploy-config.yml && \
  grep -nE '^(install|production|runtime_registry|chart_registry|GITEE_LICENSE_SERVER_HOST|https_enabled|INIT_DEMO_DATA_ENABLE|apps_create_tenant_db|gidDeploy):' group_vars/all/deploy-config.yml"
```

| 键 | 取值 | 说明 |
|---|---|---|
| `install` | `yes` 全新安装（先 delete 再 install）/ `no` 只升级 | 重装或改配置时最关键的一项 |
| `production` | 与 plan 一致 | `true` 走 `*-prod.j2` values，HA |
| `runtime_registry` | 在线 `docker-hub.gitee.work`；离线 `hub.gitee.local:5000` | 镜像仓库 |
| `chart_registry` | 在线 `osc-nexus`；离线 `local-chartmuseum` | chart 仓库 |
| `GITEE_LICENSE_SERVER_HOST` | plan 的 license 地址 | 与 `[license_server]` 一致 |
| `https_enabled` / `https_port` / `http_redirect_https` | 与 plan 一致 | https 需要 `files/ssl_certs/tls.crt|key` |
| `INIT_DEMO_DATA_ENABLE` | plan 的 `demoInit` | demo 初始化总开关 |
| `apps_create_tenant_db` | 含 `team` 时 `false`，否则 `true` | 应用中心是否建租户库 |
| `gidDeploy` | plan 的 `gidDeploy` | 含 pipe 时是否带集成交付 |
| `ai_install` | 默认 `true`；不卖 AI 能力设 `false` | 控制 gid-hermes / repo-ai |
| `domain_port` | 默认 `80` | 网关 HTTP NodePort，也是所有 URL 的端口来源 |
| `GIEE_CODE_SSH_PORT` | 默认 `30004` | 多套环境时查端口冲突 |
| `STORAGECLASS*` | 必须与集群实际 SC 一致 | 默认 `managed-nfs-storage` / `local-path` / `*-delete`，不一致会 PVC Pending |

> `REPO_TYPE` 是死配置（模板不读），cloudide 是否集成 code 由 `deploy_gitee_code` 决定，不要按 README 去改 `REPO_TYPE`。

## 四、执行顺序

| # | 步骤 | 命令（容器内） |
|---|---|---|
| 1 | license | `ansible-playbook gitee-license.yml` |
| 2 | 命名空间 | `ansible-playbook gitee-ns.yml -e namespace=<ns> -e host=<domain>` |
| 3 | 入口网关 | `ansible-playbook gitee-access-gateway.yml -e namespace=<ns> -e host=<domain>` |
| 4 |（可选）中间件 | `ansible-playbook middleware-container.yml -e namespace=<ns>` |
| 5 | gitee-one（必须） | `ansible-playbook gitee-one.yml -e namespace=<ns> -e host=<domain>` |
| 6 |（可选）demo 初始化 | `ansible-playbook gitee-demo-init.yml -e host=<domain>` |
| 7+ | 各产品 | 见下表 |

说明：

- **license** 在 `[license_server]` 机器上装 `gitee-license` systemd 服务，不传 namespace/host。部署后自检 `systemctl is-active gitee-license`。
- **中间件默认不用单独跑**：产品 role 的 `meta/main.yml` 已声明 mysql/pg/redis/minio/es/kafka/litellm 依赖，`external: false` 时自动装。只有"先集中铺中间件""用 SeaweedFS 替换 Minio""接外部数据库"三种场景需要 `middleware-container.yml` 或 `middleware-systemd*.yml`。
- **网关必须在 ns 之后**：它引用命名空间内的镜像 secret 与证书 secret。
- **demo 初始化必须在 one 全部 Pod Running 之后**，它先请求 `/apps/api/v1/tenant/ready/osc`，最多等 60×30s。

## 五、产品命令与依赖

| 产品 | 命令（容器内，`<ns>`/`<domain>` 已替换） | 前置 / 备注 |
|---|---|---|
| code | `ansible-playbook gitee-code.yml -e namespace=<ns> -e host=<domain> -e gitee_code_local_path=<false 或 true>` | `false` 用共享 NFS（POC），`true` 用 hostPath（生产独占节点）；与 pipe/scan/insight/team 有开关联动 |
| scan | `ansible-playbook gitee-scan.yml -e namespace=<ns> -e host=<domain>` | 可独立于 code |
| jobcenter | `ansible-playbook gitee-jobcenter.yml -e namespace=<ns> -e host=<domain>` | pipe 链第 1 步 |
| pipe | `ansible-playbook gitee-pipe.yml -e namespace=<ns> -e host=<domain>` | 链第 2 步；首装保持 `IPIPE_INSTALL_CRD: true` |
| opera | `ansible-playbook gitee-opera.yml -e namespace=<ns> -e host=<domain>` | **pipe 链第 3 步，pipe 组件，不单独部署** |
| jobcenter-tekton | `ansible-playbook gitee-jobcenter-tekton.yml -e namespace=tekton -e minio_k8s_namespace=<ns> -e host=<domain>` | 链第 4 步；节点需 `gitee/pipe.tekton=true` 标签 |
| wiki | `ansible-playbook gitee-wiki.yml -e namespace=<ns> -e host=<domain>` | 随后部署 office |
| office | `ansible-playbook gitee-office.yml -e namespace=<ns> -e host=<domain>` | wiki 的附件预览组件 |
| insight | `ansible-playbook gitee-insight.yml -e namespace=<ns> -e host=<domain>` | 只 prompt namespace，统一传 host 也无害 |
| team | `ansible-playbook gitee-team.yml -e namespace=<ns> -e host=<domain>` | 必须先 `apps_create_tenant_db: false`；code 需 `deploy_gitee_proxima: true` |
| repo | `ansible-playbook gitee-repo.yml -e namespace=<ns> -e host=<domain>` | 宿主目录 `gitee_repo_host_path`（默认 `/data/gitee-repo-storage`） |
| gid | `ansible-playbook gitee-gid.yml -e namespace=<ns> -e host=<domain>` | 需要 repo 已就绪；`ai_install: true` 才装 hermes |
| cloudide | `ansible-playbook gitee-cloudide.yml -e namespace=<ns> -e host=<domain> -e gitee_cloudide_local_path=<false 或 true>` | **只支持域名、只支持 x86**；依赖 code、可删除 StorageClass、`ide` 命名空间；未装监控时把 `cloudide_grafana_database.prometheus.enable` 改 `"0"` |
| ops | `ansible-playbook gitee-ops.yml -e namespace=<ns> -e host=<domain>` | 告警平台，POC 一般不装 |
| backup | `ansible-playbook gitee-backup.yml -e namespace=<ns>` | JG POC 断电保护，备份写 NFS |
| sense | `ansible-playbook gitee-sense.yml -e namespace=gitee -e middleware_namespace=gitee -e host=<domain>` | **仅 ns=gitee**；模板硬编码 `.gitee.svc` |
| api-autotest | `ansible-playbook gitee-api-autotest.yml -e namespace=<ns> -e host=<domain> -e execProduct=one,code,...` | license 必须已激活；全量约 40 分钟。**由 `lts-deploy-autotest` 自动执行，不要手动重复跑** |

执行顺序建议：`code → scan → jobcenter → pipe → opera → jobcenter-tekton → wiki → office → insight → team → repo → gid → cloudide → ops/sense`。`gid` 要在 `repo` 之后；`cloudide` 要在 `code` 之后。

## 六、每个应用后的检查

```bash
lts_ssh_run 40-apps-config "应用 Pod 检查" "kubectl -n <ns> get pods | grep -Ev 'Running|Completed|NAME' || echo 'pods ok'; \
  helm list -n <ns> | grep -Ev 'NAME' | tail -20"
```

- 新 Pod 2~5 分钟内 `Running` 且 READY 全满；`Init`/`ContainerCreating` 属正常过渡。
- 有异常先 `kubectl -n <ns> describe pod <pod>` 与 `logs --previous`，再决定重跑还是修配置。
- `gitee-one` 的 `post_tasks`（`finalize-navigation`）在 Redis 未就绪时可能报错，但**产品本身已部署成功**：把它当"软失败"，确认 one 的 Pod 全 Running 后继续后续产品，并在报告里提示人工复核网关路由缓存。

## 七、重跑与回退

| 场景 | 做法 |
|---|---|
| 只改配置/镜像 tag，不想中断服务 | `install: no` 后重跑对应 playbook（走 helm upgrade） |
| 重装某产品 | 保持 `install: yes` 重跑（会 delete + install，服务中断）；或先 `helm uninstall <release> -n <ns>` 再跑 |
| 产品部署失败 | 看 `helm history`/Pod events；修正后再跑同一 playbook |
| 想跳过某产品 | 不要用 `gitee-all.yml`；直接不执行对应 playbook |
| pipe 环境要删命名空间 | 必须先 `helm uninstall` 所有 pipe 相关 release，再删 ns（pipe 使用全局用户角色） |

## 八、自动进入接口自动化

应用清单全部执行完（`state.stage = apps-ready`）后，**默认自动加载 `lts-deploy-autotest`**，按本次实际部署的产品生成 `execProduct` 并执行测试；`plan.apiAutotest=false` 或用户明确不要测试时才跳过（在报告里写明原因）。

不要在这里手动再跑一次 `gitee-api-autotest.yml`——测试由 autotest 技能负责等待完成、抓日志和归档，重复执行会产生脏数据。

## 九、产出

- 每个应用记录到 `./.lts-deploy/<run-id>/apps-result.json`：`{app, playbooks[], status, pods, helm, startedAt, finishedAt, note}`。
- 全部完成后把 `state.json` 置为 `apps-ready`，加载 `lts-deploy-verify`。
