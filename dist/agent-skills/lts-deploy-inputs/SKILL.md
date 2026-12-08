---
name: "lts-deploy-inputs"
description: "部署参数收集与校验技能。当 lts-deploy 工作流开始、或用户要新建/修改一次环境部署计划时加载；负责按在线/离线分别收集目标服务器、仓库分支、域名、命名空间、应用清单、离线包等信息，校验后写出 plan.json / plan.md。"
compatibility: "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
metadata:
  version: "1.1.0"
  homepage: "https://github.com/kwaisu/lts-deploy"
  tags: "deployment,ansible,gitee,lts"
---

# 部署参数收集与计划生成

你负责把用户口述的需求变成一份**可执行的部署计划**。原则：用户已给出的不要重复问；有默认值的先给默认值再让用户确认；**不要替用户决定生产/测试（production）、https、域名、命名空间、应用清单**。

## 日志（本阶段必须写）

```bash
export RUN="$PWD/.lts-deploy/<run-id>"; mkdir -p "$RUN/logs"
log_line() { printf '[%s] %-7s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$1" "$2" >> "$RUN/deploy.log"; }
run_log() { local s=$1 desc=$2; shift 3; log_line START "$desc"; "$@" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"; local rc=${PIPESTATUS[0]}; log_line END "rc=$rc $desc"; return $rc; }
```

本阶段日志名：`00-inputs.log`（本机参数校验命令如 `git ls-remote`、`curl -I` 用 `run_log 00-inputs "<说明>" -- <命令>` 包裹）。建立运行目录时同时创建 `deploy.log` 与 `output.log`，写入第一行计划摘要；不要把 SSH 密码、令牌写进日志。本阶段不连目标服务器，不需要 `lts_ssh`。

## 一、先确认部署类型

`mode` 只有两个值：

- `online`：目标服务器能访问公网，代码用 `git clone`，镜像与 chart 来自公网仓库。
- `offline`：目标服务器不能访问公网（或客户要求离线），代码与制品来自离线安装包，用 `wget` 下载后解压到 `/data`。

用户没说明时用提问工具（Claude Code `AskUserQuestion`；其他宿主用等价的提问工具）二选一，并附一句差异说明（见 `lts-deploy` 技能的类型对照表）。

## 二、参数表

### 2.1 公共参数（两种类型都要）

| 字段 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `mode` | 是 | — | `online` 或 `offline` |
| `masterIp` | 是 | — | 首个 master / 部署执行节点 IP，one-ansible 的 `--master-ip` |
| `nodeIps` | 否 | 空 | 额外的 node 节点 IP，多个用逗号分隔；单节点部署不填 |
| `ha` | 否 | `false` | 是否高可用部署（one-ansible 的 `--ha`） |
| `otherMasterIps` | `ha=true` 时必填 | 空 | 其他 master 节点 IP，逗号分隔 |
| `sshUser` | 否 | `root` | SSH 用户；one-ansible 要求 root 安装 |
| `sshPort` | 否 | `22` | SSH 端口 |
| `sshAuth` | 是 | — | `key`（提供私钥路径）或 `password`（提供密码） |
| `oneAnsibleRepo` | 在线必填 | `https://osc.gitee.work/enterprise/enterprise__system/one-ansible.git` | one-ansible 仓库地址 |
| `giteeAnsibleRepo` | 在线必填 | `https://osc.gitee.work/enterprise/enterprise__system/gitee-ansible.git` | gitee-ansible 仓库地址 |
| `branch` | 否 | `release-poc-7.2.0` | 两个仓库使用同一个分支；用户要求不同分支时分别记录 `oneBranch` / `giteeBranch` |
| `dataDir` | 否 | `/data` | 安装数据目录，对应 one-ansible 的 `global_data_dir`；仓库克隆到 `<dataDir>/one-ansible`、`<dataDir>/gitee-ansible` |
| `domain` | 是 | — | 业务访问域名或 IP（`app_domain`），**不带 `http://` 前缀** |
| `namespace` | 否 | `gitee` | 产品部署命名空间（`ns`），需符合 DNS-1123（小写字母/数字/`-`） |
| `apps` | 是 | — | 要部署的应用清单（见第三节目录），`gitee-one` 始终自动包含，不用用户勾选 |
| `production` | 否 | `false` | 是否生产/高可用形态（影响 values 模板与 code/cloudide 的 local_path） |
| `https` | 否 | `false` | 是否启用 HTTPS；为 `true` 时必须已把证书放到 `gitee-ansible/files/ssl_certs/tls.crt|tls.key`（signed by 公信 CA） |
| `licenseServer` | 否 | 等于 `masterIp` | license 服务地址（`GITEE_LICENSE_SERVER_HOST`） |
| `demoInit` | 否 | `false` | 是否执行 demo 数据初始化；POC 常为 `true`，生产为 `false` |
| `apiAutotest` | 否 | `true` | 应用部署完成后自动跑接口自动化（覆盖本次部署的全部产品，约 40 分钟）；需 license 已激活，设为 `false` 可跳过 |
| `gidDeploy` | 否 | `true` | 部署 pipe 时是否同时部署集成交付（gid） |

### 2.2 在线部署追加参数

| 字段 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `registryUrl` | 否 | `docker-hub.gitee.work` | one-ansible 的 `--registry-url`，公网镜像仓库 |
| `chartUrl` | 否 | `https://osc.gitee.work/repo/api/helm/gitee-helm-prod` | one-ansible 的 `--chart-url`，公网 chart 仓库 |
| `gitCredential` | 否 | 无 | 仓库需要认证时：HTTPS 用户名/令牌，或已配置的 SSH key；凭据只用于 clone，不写进 plan.md |

### 2.3 离线部署追加参数

| 字段 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `onePackageUrl` | 是 | — | one-ansible 离线综合包（约 8G，含镜像/chart/ansible）的 http(s) 地址或目标服务器上的已有路径 |
| `giteePlaybookUrl` | 是 | — | gitee-ansible playbook 离线包（`gitee-ansible-playbook-*.tar.gz`）地址或路径 |
| `giteeArtifactsUrl` | 是 | — | gitee-ansible 镜像与 chart 制品包（`gitee-ansible-artifacts-*.tar.gz`）地址或路径 |
| `checksums` | 否 | 无 | 各包的 sha256/md5，用于下载后校验 |
| `pkgDir` | 否 | `<dataDir>/.lts-deploy/pkg` | 离线包下载保存目录（解压目标见 lts-deploy-offline） |
| `hasLocalPackage` | 否 | `false` | 离线包已在目标服务器上（不再 wget）时为 `true` |

敏感字段（`sshAuth` 的密码、`gitCredential`、仓库凭据）**不写入 `plan.json` 的明文字段**：写入同目录 `secrets.env`（权限 `600`），`plan.json` 只记录 `"secretRef": "secrets.env"`。

## 三、应用目录（`apps` 取值）

产品位共 13 个：**底座 `one` 固定 1 个（自动包含，不用勾选），用户可选 12 个**。下表是可选应用；`gitee-one` 是底座，任何清单都自动包含且最先部署。`opera` 属于 `pipe` 的组件（主机管理），跟随 pipe 部署，**不作为独立产品提供选择**。

用提问工具收集 `apps` 时按多选列这 12 个（`code`、`team`、`pipe`、`scan`、`insight`、`wiki`、`repo`、`gid`、`cloudide`、`ops`、`backup`、`sense`）；`sense` 只在 `namespace=gitee` 时提供，`cloudide` 仅域名+x86、且依赖 `code`，选型时先问清这两点。

| 应用 | playbook | 必传变量（除 `namespace`/`host`） | 依赖/备注 |
|---|---|---|---|
| `one` | `gitee-one.yml` | — | 底座，任何清单都自动包含且最先部署 |
| `code` | `gitee-code.yml` | `gitee_code_local_path`（`false` 共享 NFS / `true` hostPath） | 与 `pipe`/`scan`/`insight`/`team` 有功能开关联动 |
| `team` | `gitee-team.yml` | — | 需 `apps_create_tenant_db: false`；code 需 `deploy_gitee_proxima: true` |
| `pipe` | `gitee-jobcenter.yml` → `gitee-pipe.yml` → `gitee-opera.yml` → `gitee-jobcenter-tekton.yml` | tekton 传 `namespace=tekton`、`minio_k8s_namespace=<ns>` | 节点需打 `gitee/pipe.tekton=true`；`gidDeploy` 控制集成交付 |
| `scan` | `gitee-scan.yml` | — | 可独立于 code |
| `insight` | `gitee-insight.yml` | — | playbook 只 prompt `namespace`，统一传 `host` 也可 |
| `wiki` | `gitee-wiki.yml` + `gitee-office.yml` | — | office 是附件预览组件，一起部署 |
| `repo` | `gitee-repo.yml` | — | 宿主目录 `/data/gitee-repo-storage`；`gid` 依赖它 |
| `gid` | `gitee-gid.yml` | — | 需 `repo` 已就绪 |
| `cloudide` | `gitee-cloudide.yml` | `gitee_cloudide_local_path`（`false`/`true`） | 只支持域名、只支持 x86；依赖 `code`、可删除 StorageClass、未装监控需关 prometheus 开关 |
| `ops` | `gitee-ops.yml` | — | 告警平台，POC 通常不需要 |
| `backup` | `gitee-backup.yml` | 只 prompt `namespace` | JG POC 断电保护；备份写 NFS |
| `sense` | `gitee-sense.yml` | `middleware_namespace=<ns>` | **仅 `namespace=gitee` 可用**（模板硬编码 `.gitee.svc`） |
| `api-autotest` | `gitee-api-autotest.yml` | `execProduct=<app1,app2>` | 不作为"应用"部署；由 `lts-deploy-autotest` 在全部产品部署完成后自动执行，execProduct 按已部署产品生成 |

**不可选的应用**（不要写进 `apps`，也不要向用户推荐）：`opera`（pipe 组件，跟随 pipe 部署，不单独选）、`sca`（playbook 缺 `sca_install` 变量，必失败）、`certificate-management`（仓库标注已废弃）、`file-server`、`gid-demo-init`（已被 pipe/gid 依赖自动串联）、`all` / `apps`（`gitee-all.yml` 引用不存在的 role 必失败，`gitee-apps.yml` 与 one 重复）。

**依赖补齐**：用户选 `pipe` 时自动补 `jobcenter`、`opera`、`jobcenter-tekton`；选 `wiki` 自动补 `office`；选 `gid` 时自动补 `repo`（gid 依赖 repo）；选 `cloudide` 但未选 `code` 时提示用户。补齐项写进 `appsResolved` 并在计划里说明**为什么补**。

## 四、校验规则

生成计划前逐条检查，不通过就向用户要正确值：

1. `masterIp` / `nodeIps` / `otherMasterIps`：IPv4 格式；`ha=true` 时至少 2 个 master。
2. `domain`：不含 `http://`、不含路径；`https=true` 时必须是域名而非 IP。
3. `namespace`：`^[a-z0-9]([-a-z0-9]*[a-z0-9])?$`，长度 ≤ 63。
4. `branch`：在线时用 `git ls-remote <repo> <branch>` 验证存在（本机执行），验证失败让用户确认分支名。
5. `apps`：必须是第三节目录里的取值；空清单视为只部署 `one` 并让用户确认。
6. 离线：三个包地址都必须可达（`curl -sI` 或目标服务器 `wget --spider`）；`giteeArtifactsUrl` 与 `giteePlaybookUrl` 不能是同一个包。
7. 在线 + `https=true`：提醒用户先把证书放进 `gitee-ansible/files/ssl_certs/`，否则部署后网关会起不来。

## 五、产出

在运行目录写两个文件（运行目录由 `lts-deploy` 指定，形如 `./.lts-deploy/<run-id>/`）：

`plan.json`（示例，字段按上面表格展开）：

```json
{
  "runId": "20261202-1147-poc-online",
  "mode": "online",
  "target": { "masterIp": "192.168.48.26", "nodeIps": [], "ha": false, "sshUser": "root", "sshPort": 22, "sshAuth": "key", "keyPath": "~/.ssh/id_rsa" },
  "repos": { "one": "https://.../one-ansible.git", "gitee": "https://.../gitee-ansible.git", "branch": "release-poc-7.2.0" },
  "dataDir": "/data",
  "domain": "poc.gitee.work",
  "namespace": "gitee",
  "appsRequested": ["code", "pipe", "scan"],
  "appsResolved": ["one", "code", "pipe", "jobcenter", "opera", "jobcenter-tekton", "scan"],
  "production": false,
  "https": false,
  "licenseServer": "192.168.48.26",
  "demoInit": true,
  "apiAutotest": true,
  "gidDeploy": true,
  "secretRef": "secrets.env"
}
```

离线时 `mode` 为 `offline`，并增加：

```json
{
  "packages": {
    "one": "https://<离线包地址>/one-ansible-offline.tar.gz",
    "giteePlaybook": "https://<地址>/gitee-ansible-playbook-7.2.0.tar.gz",
    "giteeArtifacts": "https://<地址>/gitee-ansible-artifacts-7.2.0.tar.gz",
    "checksums": {},
    "pkgDir": "/data/.lts-deploy/pkg"
  },
  "hasLocalPackage": false
}
```

`plan.md` 用人能读的表格重述同样的信息（不含密码），末尾列出"将执行的高层步骤"和"需要用户确认的破坏性动作（如有）"。

写完把 `state.json` 的 `stage` 设为 `inputs-ready`，然后向用户展示 `plan.md` 摘要并请求确认；确认后才加载 `lts-deploy-host`。

同时初始化时间线日志（后续每个阶段都会追加）：

```bash
export RUN="$PWD/.lts-deploy/<run-id>"; mkdir -p "$RUN/logs"
log_line SUMMARY "inputs-ready：mode=<online|offline> 目标=<masterIp> 域名=<domain> 命名空间=<ns> 应用=<appsResolved>"
```

告诉用户："进度可随时用 `tail -f .lts-deploy/<run-id>/deploy.log` 查看，完整输出在 `logs/` 下。"

## 六、交互技巧

- 一次提问最多问 3~4 个问题；参数多时按"服务器与登录 → 仓库与网络 → 域名与命名空间 → 应用与开关"分两三轮收集。
- 用户给出 IP 列表但没给密码/密钥时，不要默认用密码重试；先问认证方式。
- 用户说"按默认来"时，把默认值列出来让他确认一次，尤其是 `production`、`https`、`demoInit`、`apps`。
- 用户提供的域名带 `http://` 或结尾 `/` 时，规范化后回显给用户确认。
