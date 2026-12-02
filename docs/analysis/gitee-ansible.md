# gitee-ansible 分析（release-poc-7.2.0）——可执行部署手册

> 分析对象：`/Users/barry/workspace/gitee/dsh-plugin/lts-deploy/_analysis/gitee-ansible`（分支 `release-poc-7.2.0`，HEAD `26493d7`）
> 对比对象：`/Users/barry/workspace/gitee/dsh-plugin/gitee-ansible`（无 `.git`，api-autotest chart 版本为 `7.1.2-poc-release-33`，判定为 7.1.2 附近）
> 用途：为后续编写 DSH agent skill（中文）提供事实依据。**本文所有文件名均相对于 gitee-ansible 仓库根**；凡以 `one-ansible/` 开头的路径，相对于 `/Users/barry/workspace/gitee/dsh-plugin/lts-deploy/_analysis/one-ansible`。

---

## 0. 结论速览（先看这 12 条）

1. **仓库版本确认**：`group_vars/gitee-one/vars.yml:6,10,19` 的 chart 版本为 `7.2.0-release.7` / `7.2.0-release.29` / `7.2.0-RELEASE-14` → 确为 7.2.0 分支。但 `README.md:3` 仍写 "Release v7.1.2"（文档没跟上）。
2. **部署主流程文档 = `README.md`**（单机 POC + 手动 playbook 流程，含 access-gateway、离线包、deploy-config）。`README_HA.md` 是 **v7.0.0** 时代的 HA 文档（`README_HA.md:3`），已被 README.md 取代，只在需要 HA/独占节点/中间件外置细节时参考。`README_RD.md` 是**产研内部发版规范**（镜像/chart 怎么推），不是现场部署流程。`poc-checklist.md` 是部署前/后检查清单。
3. **没有 `gitee-install`、没有 `gitee-product` 之类的"总装" playbook**。执行单元就是一个个 `gitee-<product>.yml`，全部靠 `-e namespace=... -e host=...` 传参。
4. **所有 playbook 内部都写了 `vars_prompt`**（如 `gitee-one.yml:8-14`）。`-e` 传值会覆盖 prompt（vars_prompt 只在变量未定义时才问），所以 **agent 必须用 `-e`，否则会卡住等交互**。
5. **中间件是"顺带部署"的**：产品 role 的 `meta/main.yml` 里声明了 `middlewares/*` 依赖（如 `roles/gitee/gitee-one/meta/main.yml:2-28`），跑 `gitee-one.yml` 会自动装 mysql/pg/redis/minio/kafka。**`middleware-container.yml` 是"提前单独铺中间件"的可选前置步骤，不是必需**（README 只在 SeaweedFS 场景举例，`README.md:387-389`）。
6. **`gitee-one.yml` 是硬前置**，且它自己会装 DB init → liquibase init → logs → keycloak → one → base → user-sync → init-tasks → one-mcp，最后跑 `finalize-navigation`（清 gateway 路由缓存）(`roles/gitee/gitee-one/tasks/main.yml:1-526`、`gitee-one.yml:20-27`)。
7. **`gitee-all.yml` 在 7.2.0 是坏的**：引用 4 个仓库里不存在的 role（`gitee/gitee-arm`、`gitee/gitee-project`、`gitee/gitee-yapi`、`gitee/gitee-certificate`，`gitee-all.yml:17,23,26,27`；`roles/gitee/` 下确实没有）。**agent 不要用它**。`gitee-apps.yml` 只装应用中心（`gitee-apps` chart），已包含在 one 的依赖里，**独立跑会重复部署**。
8. **`deploy_onekey.sh` 有实锤 bug，7.2.0 不可用**（§6）：`--deploy` 参数没喂给 `deploy_gitee_fun` → code 的功能开关全被关；`check_podstatus()` 引用未定义变量 `$i`/`$2`；`--lite` 在 getopt 里声明为带值但 case 里不 shift；L330 用了未定义 `$ns`。**不推荐 agent 使用**。
9. **离线部署只需 3 件事**：① 两个 tar 包解开到 `/data` 并把 `gitee-ansible` 目录放到 `/data/gitee-ansible`、重启 `ansible_deploy`；② 重建 chartmuseum 索引；③ 重启 `docker-registry.service`。命令见 `README.md:80-101`（全文照抄见 §5）。
10. **`host` 永远是裸域名或 IP，不带 `http://`**：所有 values 模板自己拼协议（例：`roles/gitee/gitee-one/templates/one-values.yaml.j2:7-11`、`roles/gitee/gitee-access-gateway/templates/gitee-access-gateway.yaml.j2:13-14`）。带协议会渲染出 `http://http://x`。
11. **重跑 = 删除重装**：`roles/common/tasks/helm-install-application.yml:33-59` 先 `helm_info` 判断，已存在就 `helm delete` 再 `helm install`（不是 upgrade）。**重复执行 playbook 会中断对应产品的服务**，agent 必须知道这点。
12. **license 校验会拖垮自动化**：`README.md:699-701` 明确写"POC 版本默认启用 License 校验，未完成 License 申领会造成子产品自动化脚本批量异常、setup 部署阶段直接报错【空间数量已超出限制】"。

---

## 1. 仓库整体结构

```
gitee-ansible/                      # 仓库根 = 容器内 /data/gitee-ansible
├── ansible.cfg                     # inventory=hosts.example、log_path=./log/ansible.log、become=root
├── deploy_onekey.sh                # 一键脚本（有 bug，见 §6）
├── gdeploy                         # 容器 shell 包装器（kubectl exec 进 ansible 容器）
├── gitee-*.yml                     # 24 个 playbook，产品入口（见 §3）
├── middleware-container.yml        # 容器化中间件（可选前置）
├── middleware-systemd.yml          # 物理机 SeaweedFS（hosts: swfs_server）
├── middleware-systemd-tools.yml    # SeaweedFS 的 svc + rclone 工具
├── node_label_and_taint.yml        # 节点打标签+污点（仅 HA/独占节点）
├── offline-installed.yml           # 装 kubernetes-core collection（hosts: localhost）
├── configure-python.yml            # 探测 OS/架构写 ansible_python_interpreter
├── create_repo_repository.sh       # 建 nexus generic/docker 仓库（辅助脚本，现场一般不用）
├── hosts.example / hosts-baiducloud.example
├── requirements.yml                # collections: ./files/ansible/kubernetes-core-1.1.1.tar.gz
├── docs/                           # development.md、ansible-fact-example.json、troubleshoot/
├── docker/kubernetes-{arm,x86}/kubectl   # 两个架构的 kubectl 二进制（7.2.0 新增目录）
├── files/
│   ├── ssl_certs/                  # tls.crt/tls.key（One）、wildcardtls.crt/key（CloudIDE）
│   └── yamls/                      # gitee-mysql-svc.yaml、gitee-postgres-svc.yaml（外置 DB）
├── group_vars/
│   ├── all/                        # 全局变量（8 个文件，见 §7）
│   └── gitee-*/                    # 每个产品的 chart 包名+版本
├── images/*.list                   # 离线打包用的镜像清单（23 个）
├── log/                            # ansible.log 输出目录（.gitignore 忽略）
├── offline_package/                # 产研侧打离线包用的 2 个脚本（不是现场用的）
├── playbooks/ssh-access.yml        # 免密登录辅助（7.2.0 新增目录）
├── roles/
│   ├── base/ common/ docker-registry/ license-server/
│   ├── gitee/                      # 23 个产品 role
│   └── middlewares/                # 14 个中间件 role
├── scripts/{code,cloudide}/replace_images.sh   # 根据 images/*.list 刷新 values 里的镜像 tag
└── tools/ansible/                  # ansible-runner StatefulSet（集群内跑 ansible，可选方案）
```

### 1.1 四份文档各讲什么

| 文档 | 版本标记 | 面向对象 | 内容 | 本次是否主流程 |
|---|---|---|---|---|
| `README.md` | `:3` Release v7.1.2（实际代码是 7.2.0） | 现场实施 | 环境前置检查、离线包、hosts/deploy-config 修改、license、ns+access-gateway、DB/对象存储外置、逐产品部署命令、卸载、自动化要求 | ✅ **主流程**（单机 POC） |
| `README_HA.md` | `:3` Release v7.0.0 | 现场实施（生产/HA） | 上面内容的 HA 版本：独占节点标签、Istio 路由冲突处理、企业设置/导航/插件排障、clickhouse 卸载顺序等 | ⚠️ 参考件；其中"解决路由冲突"用 Istio VS，7.2.0 已改成 Redis 路由缓存（`roles/gitee/gitee-one/tasks/refresh-gateway-routes.yml`），**该节已过时** |
| `README_RD.md` | 无版本 | 产研 | 仓库结构、`docker login/push`、`helm package`+curl 上传 nexus、chart 版本更新位置（`group_vars/<product>/vars.yml`）、`images/xxx.list` 的作用 | ❌ 与现场部署无关 |
| `poc-checklist.md` | 无版本 | 现场实施 | 部署前 9 项检查（hostname/hostname -i/DNS/时间/证书/lsblk/resolv.conf）+ 部署后 6 项检查（get cs/nodes/certs/pods/top/events） | ✅ 验收用，建议做成 skill 的"预检/后检"命令 |

其它：`docs/troubleshoot/ns_terminating.md` 给的是"卡在 Terminating 的 ns 怎么强删"（借助 `kubectl proxy` + `/finalize`），`docs/troubleshoot/README.md` 只有一句 `journalctl -u kubelet`。

### 1.2 执行模型（和 one-ansible 的衔接）

- 所有 ansible 命令都在宿主机上通过 `nerdctl exec -w /data/gitee-ansible ... ansible_deploy` 进容器执行（`README.md:203,215`）。
- `ansible.cfg:3` 固定 `inventory = hosts.example`，`:12` 固定 `log_path = ./log/ansible.log`，`:6` 固定 `private_key_file= /root/.ssh/id_rsa_osc_ansible`，`:21-23` 全部 `become=root`。
- **`license_server` / `swfs_server` 组的主机同样要被 ansible SSH 登录**（`gitee-license.yml:1`、`middleware-systemd.yml:3`）。容器内需要能免密 root 登录这些 IP；否则会 `UNREACHABLE`。仓库里没有 ssh 密码变量，只能用 one-ansible 的 `ssh-access.yml` 先打通（`one-ansible/playbooks` 无此文件，实际在 `one-ansible/ssh-access.yml`，`setup.sh:588` 调用），或 `-e ansible_ssh_pass=...`（`ansible.cfg` 未预置）。
- `gdeploy` 是对上述命令的封装（`gdeploy:4-6,75`）：`NAMESPACE=ansible`、`POD_FILTER=ansible-deploy`、`WORKDIR=/data/gitee-ansible`；`gdeploy -n gitee -d poc.gitee.work` 直接进带 `ns`/`app_domain` 环境变量的 shell（`gdeploy:100-103`）。**注意它找 Pod 的 namespace 是 `ansible`，而 README 里用的是 `nerdctl exec` 直接进本机容器，两条路都可行。**

---

## 2. 部署主流程

```
【one-ansible 已完成】K8s + ansible_deploy 容器 + 镜像仓库(5000) + chartmuseum(32080) + storageclass + 可 SSH
        │
        ├─(离线) 解 gitee-ansible-playbook + gitee-ansible-artifacts → 重启 ansible_deploy
        ├─(离线) 重建 chartmuseum 索引 → 重启 docker-registry.service
        │
   ① 改 hosts.example（[kubectl] + [license_server]，单机同一个 IP）
   ② 改 group_vars/all/deploy-config.yml（runtime_registry / chart_registry / GITEE_LICENSE_SERVER_HOST / https_enabled / apps_create_tenant_db / INIT_DEMO_DATA_ENABLE）
   ③ (HA/独占节点) 改 deploy-config production:true → ansible-playbook node_label_and_taint.yml
   ④ ansible-playbook gitee-license.yml                        # hosts: license_server
   ⑤ ansible-playbook gitee-ns.yml -e namespace -e host        # ns + rbac + imagePullSecret + pipe-kubeconfig
   ⑥ ansible-playbook gitee-access-gateway.yml -e namespace -e host   # 外部入口(NodePort)
   ⑦ (可选) middleware-container.yml -e namespace              # 提前铺中间件
   ⑧ ansible-playbook gitee-one.yml -e namespace -e host       # 底座【必须】
   ⑨ (可选) ansible-playbook gitee-demo-init.yml -e host       # 必须等 one 全部 Pod Running
   ⑩ 逐产品：code → scan → jobcenter → pipe → opera → jobcenter-tekton → wiki → office → insight → team → repo → gid → cloudide → ops
   ⑪ (可选) api-autotest / backup
   ⑫ 验证 + (必要时) 清异常 Pod
```

顺序依据（不是拍脑袋）：

- one 是底座：`README.md:418`、`roles/gitee/gitee-one/meta/main.yml:29-31`（one 依赖 `gitee-apps` 应用中心）。
- demo 在 one 之后：`README.md:426`、`roles/gitee/gitee-demo-init/tasks/main.yaml:30-45`（先轮询 proxima `apps_health_path` 200 再装插件）。
- pipe 链路：`roles/gitee/gitee-pipe/pipeline/meta/main.yml:8`（pipeline 依赖 gitee-file-server）、`roles/gitee/gitee-pipe/gitee-jobcenter/tasks/main.yaml:1-5`（jobcenter 等 api-gateway available）、`roles/gitee/gitee-pipe/pipeline/templates/ipipeline-values.yaml.j2:120`（pipe 指向 jobcenter svc）。
- gid 依赖 repo：`roles/gitee/gitee-gid/gitee-integrated-delivery/tasks/main.yaml:5-23`（等 `gitee-repo-service`、`gitee-repo-nginx` ready）→ **repo 必须早于 gid**。
- cloudide 依赖 code：`roles/gitee/gitee-cloudide/templates/gitee-cloudide-values.yaml.j2:145,165-166`（`REPO_TYPE` 由 `deploy_gitee_code` 决定、`CODE_SERVER_URL: http://gitee-code:3000`）。
- team（proxima）依赖 apps：`roles/gitee/gitee-team/meta/main.yml` 无 apps，但 `gitee-team.yml:3-6` 引入了 `group_vars/gitee-apps`；proxima 通过 app 市场与 one 集成，实践顺序 one → team。

---

## 3. 应用目录与执行顺序

### 3.1 产品 → playbook → role → 依赖 → 顺序（24 个 playbook）

| # | 产品 | playbook | role | vars_files（关键） | 硬依赖 / 注意 | 顺序 |
|---|---|---|---|---|---|---|
| 0 | 节点标签 | `node_label_and_taint.yml` | 无（纯 task） | — | 仅 `production:true` 或独占节点；单机跳过 | 前置(可选) |
| 1 | license | `gitee-license.yml` | `license-server` | — | hosts=`license_server`；装 systemd 服务 `gitee-license` | 1 |
| 2 | 命名空间 | `gitee-ns.yml` | `gitee/gitee-namespace` | `group_vars/gitee-access-gateway` | 建 ns、RBAC、`osc-nexus-hub` secret、`pipe-kubeconfig` cm | 2 |
| 3 | 入口网关 | `gitee-access-gateway.yml` | `gitee/gitee-access-gateway` | `group_vars/gitee-access-gateway` | 需要 ns 已存在；给 master 打 `gitee/gitee.access-gateway=true`；NodePort 80/443/30004/30006 | 3 |
| 4 | 中间件(可选) | `middleware-container.yml` | `middlewares/*` | `group_vars/gitee-middlewares` | mysql-multi-master / postgresql / elasticsearch / minio / redis-ha / kafka / litellm（`middleware-container.yml:12-19`） | 4(可选) |
| 5 | **底座 one** | `gitee-one.yml` | `gitee/gitee-one` + `gitee/gitee-gateway/gateway-deploy` | `gitee-one`、`gitee-gateway/...`、`gitee-apps`、`gitee-middlewares`、`gitee-api-autotest` | 依赖 mysql/pg/redis/minio/kafka + **gitee-apps**；post_tasks 跑 finalize-navigation | **5（必须最先）** |
| 6 | demo 初始化 | `gitee-demo-init.yml` | `gitee/gitee-demo-init` | 无（用 all） | 必须等 one 全部 Pod Running；读 `roles/gitee/gitee-demo-init/files/*.zip` 装应用市场插件 | 6(可选) |
| 7 | code | `gitee-code.yml` | `gitee/gitee-code` | code/sca/apps/api-autotest/middlewares | 依赖 mysql/redis/kafka/es/litellm；`-e gitee_code_local_path=false|true` | 7 |
| 8 | sca | `gitee-sca.yml` | `gitee/gitee-sca` | sca/middlewares | **`sca_install` 变量仓库内未定义**（`roles/gitee/gitee-sca/tasks/main.yml:18,30`）→ 直接跑会失败；且有 sca role 也无 playbook 串起来；**不建议部署** | 7.5(⚠️) |
| 9 | scan | `gitee-scan.yml` | `gitee/gitee-scan` | scan/middlewares | 依赖 mysql/redis/minio/es/litellm；独立于 code 也可 | 8 |
| 10 | jobcenter | `gitee-jobcenter.yml` | `gitee/gitee-pipe/gitee-jobcenter` | jobcenter/middlewares | 等 `gitee-api-gateway` available；装 `pipe-baseapp` | 9 |
| 11 | pipe | `gitee-pipe.yml` | `gitee/gitee-pipe/pipeline` | pipeline/file_server/pipe-certificate/middlewares | meta 依赖 gitee-file-server；需要 `IPIPE_INSTALL_CRD:true`（首装）；`jobCenterSvcEndpoint` 指向 jobcenter | 10 |
| 12 | opera | `gitee-opera.yml` | `gitee/gitee-opera` | opera/gitee-log/middlewares | meta 依赖 clickhouse-operator + clickhouse；`gidDeploy` 影响 pipe 是否显示集成交付 | 11 |
| 13 | tekton | `gitee-jobcenter-tekton.yml` | `gitee/gitee-pipe/gitee-jobcenter-tekton` | jobcenter-tekton/middlewares | **`-e namespace=tekton -e minio_k8s_namespace=<主ns>`**；自建 `tekton-resolvers` ns；Pod 要落在 `gitee/pipe.tekton=true` 节点 | 12 |
| 14 | wiki | `gitee-wiki.yml` | `gitee/gitee-wiki` | wiki/middlewares | 依赖 mysql/pg/redis/minio/es/litellm；**要配合 `gitee-office.yml`**；HA 需 `kubectl label node <n> scope=gitee-wiki` | 13 |
| 15 | office | `gitee-office.yml` | `gitee/gitee-office` | office/middlewares | wiki 的 office 能力；`bucket_name.office` + `db_name.office` | 14 |
| 16 | insight | `gitee-insight.yml` | `gitee/gitee-insight` | insight/middlewares | 依赖 postgresql + litellm；demo 数据时间窗 2022-12-01~2023-03-31 | 15 |
| 17 | team | `gitee-team.yml` | `gitee/gitee-team` | team/apps/middlewares/api-autotest | proxima chart；**必须 `apps_create_tenant_db: false`**；有 team 时 code 要 `deploy_gitee_proxima: true` | 16 |
| 18 | repo | `gitee-repo.yml` | `gitee/gitee-repo` | repo/middlewares | 依赖 mysql/redis/litellm；装 repo-initialize → repo → data-init → repo-ai(当 `ai_install`) | 17 |
| 19 | gid | `gitee-gid.yml` | `gitee/gitee-gid/{gitee-integrated-delivery,gid-demo-init,gitee-gid-hermes}` | integrated-delivery/middlewares | **要 repo 已就绪**；`gidDeploy:true`；`ai_install:true` 才装 hermes（`gitee-gid.yml:18-19`） | 18 |
| 20 | cloudide | `gitee-cloudide.yml` | `gitee/gitee-cloudide` | cloudide/middlewares | 只支持域名、只支持 x86；`-e gitee_cloudide_local_path=false`；要 `STORAGECLASS_DELETE`/`local-path-delete`；要 `ide` ns；IDE Pod 的 toleration 是 `gitee-ide=true` | 19 |
| 21 | 告警平台 ops | `gitee-ops.yml` | `gitee/gitee-ops` | ops/middlewares | POC 一般不装（`README.md:593`）；依赖 mysql/redis/kafka | 20(可选) |
| 22 | sense | `gitee-sense.yml` | `gitee/gitee-sense` | ops/middlewares | 多一个 prompt `middleware_namespace`；模板硬编码 `.gitee.svc`（`roles/gitee/gitee-sense/templates/sense-stack-values.yaml.j2:66`）→ **只适用 ns=gitee** | 20(可选) |
| 23 | 自动化测试 | `gitee-api-autotest.yml` | `gitee/gitee-api-autotest` | api-autotest | `-e execProduct=one,code,...`；需要 license 已激活 | 最后 |
| 24 | 备份 | `gitee-backup.yml` | `gitee/gitee-backup` | middlewares | JG POC 断电场景；给 master 打 `gitee/gitee.backup=true` | 最后(可选) |
| — | 证书管理 | `gitee-certificate-management.yml` | `gitee/gitee-pipe-certificate` | pipe/certificate/middlewares | `group_vars/gitee-pipe-certificate/vars.yml:2` 注释"已废弃" | ❌ 不部署 |
| — | 全量 | `gitee-all.yml` | 14 个 role | — | **引用 4 个不存在的 role → 必然失败** | ❌ 禁用 |
| — | 应用中心 | `gitee-apps.yml` | `gitee/gitee-apps` | apps/middlewares/api-autotest | one 已内含；单独跑会重复 | ❌ 不单独跑 |
| — | gid demo | `gitee-gid-demo-init.yml` | `gitee/gitee-gid/gid-demo-init` | integrated-delivery/middlewares | 已被 `gitee-gid.yml:17` 串联 | 不单独跑 |
| — | file-server | `gitee-file-server.yml` | `gitee/gitee-pipe/gitee-file-server` | pipe/file_server | 已被 pipe 的 meta 串联 | 不单独跑 |

### 3.2 逐个回答任务书里点名的依赖

- **gitee-one 是底座必须先部署**：`README.md:418`（原文"`gitee-one` 为 `devops` 所有产品的底座，故此必须先部署"）。
- **pipe 需要 jobcenter / opera / jobcenter-tekton**：`README.md:487-502` 一次给出 4 条命令（jobcenter → pipe → opera → jobcenter-tekton）。代码侧证据：`roles/gitee/gitee-pipe/pipeline/templates/ipipeline-values.yaml.j2:119-120`（ipipe 指 `pipeSvcEndpoint`、jobCenter 指 `jobCenterSvcEndpoint`）、`roles/gitee/gitee-pipe/gitee-jobcenter/tasks/main.yaml:1-5`（等 api-gateway）、`roles/gitee/gitee-opera/templates/opera-values.yaml.j2:17,40-43`（opera 下载走 pipe 的 s3 代理、用 `bucket_name.pipe.opera`）。
- **code 的 local_path 开关**：`gitee-code.yml:18-21`（prompt，默认 no）→ `roles/gitee/gitee-code/tasks/main.yml:23-44`。`false` 走 `code-values.yaml`（NFS/共享存储，POC 用），`true` 走 `code-values-local.yaml`（hostPath，独占节点/生产用）。README 对应：`README.md:452-462`。
- **cloudide 依赖 code / REPO_TYPE / storageclass / prometheus**：
  - code：`REPO_TYPE: {% if deploy_gitee_code | bool %}OSC{% else %}NONE{% endif %}`（`roles/gitee/gitee-cloudide/templates/gitee-cloudide-values.yaml.j2:145`）、`CODE_SERVER_URL: http://gitee-code:3000`（`:165-166`）。⚠️ **`deploy-config.yml:324` 里的 `REPO_TYPE: "NONE"` 是死配置，模板不读它**（README `:519` 让你改 REPO_TYPE 是过时说法）。
  - storageclass：`KUBE_STORAGE_CLASS: {{ STORAGECLASS_LOCAL_DELETE if gitee_cloudide_local_path else STORAGECLASS_DELETE }}`（`:155`），默认值 `managed-nfs-storage-delete` / `local-path-delete`（`deploy-config.yml:181-182`）。要求 StorageClass 的 `reclaimPolicy: delete`（`README.md:522`）。
  - prometheus：`cloudide_grafana_database.prometheus.enable`（`:89-94` 模板；`deploy-config.yml:346-356` 默认 `"1"`，且默认指向 `vm-cluster-victoria-metrics-cluster-vmselect.monitor:8481`）。**没装监控就把 enable 改 "0"**（`README.md:529-536`）。
  - 还有一条 README 没说但代码要求：IDE Pod 带 toleration `gitee-ide=true`（`:162-163`），要与 `node_label_and_taint.yml:95-101` 的 `groups['ide-workspace']` 配合；单机无该 taint 也能调度（toleration 只是允许，不是必须）。
- **team 需要 `apps_create_tenant_db=false`**：`README.md:408-414,573`；`deploy-config.yml:24-25`（默认已经是 false）。
- **wiki 要 office**：`README.md:548-555`（wiki 与 office 两条命令并列）；`roles/gitee/gitee-wiki/templates/wiki-values.yaml.j2:122-125`（wiki 用 `bucket_name.office` / `db_name.office`）。
- **gitee-all.yml / gitee-apps.yml**：见 §3.1 表格最后三行——前者坏、后者冗余。

---

## 4. 每个 playbook 的变量与最小命令

### 4.1 变量来源与优先级

1. `group_vars/all/*.yml` —— 全局（所有 playbook 都自动加载，因为 inventory 同目录下有 `group_vars/all`）。
2. playbook 内 `vars_files` —— 产品级 chart 版本等。
3. `vars_prompt` —— `namespace`、`host`、`gitee_code_local_path`、`gitee_cloudide_local_path`、`extend_host`、`execProduct`、`middleware_namespace`。**`-e` 优先于 vars_prompt**（Ansible 的 extra vars 最高优先级），所以必须 `-e`。
4. 少数 role 内 `defaults`（`roles/gitee/gitee-gid/gitee-integrated-delivery/defaults/main.yml:5-14`、`roles/gitee/gitee-demo-init/defaults/main.yml:2-18`）。

### 4.2 变量表（playbook 维度）

| playbook | `-e` 必需 | `-e` 可选/特殊 | 最小命令（容器内） |
|---|---|---|---|
| `gitee-license.yml` | 无（用 hosts + deploy-config） | — | `ansible-playbook gitee-license.yml` |
| `gitee-ns.yml` | `namespace` `host` | — | `ansible-playbook gitee-ns.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-access-gateway.yml` | `namespace` `host` | — | `ansible-playbook gitee-access-gateway.yml -e namespace=<ns> -e host=<domain>` |
| `middleware-container.yml` | `namespace` | — | `ansible-playbook middleware-container.yml -e namespace=<ns>` |
| `middleware-systemd.yml` | `namespace` | `-i` 会用到 `[swfs_server]` | `ansible-playbook middleware-systemd.yml -e namespace=<ns>` |
| `middleware-systemd-tools.yml` | `namespace` | — | `ansible-playbook middleware-systemd-tools.yml -e namespace=<ns>` |
| `node_label_and_taint.yml` | 无（读 groups） | 需 `production: true` | `ansible-playbook node_label_and_taint.yml` |
| `gitee-one.yml` | `namespace` `host` | `dryrun`/`chart_dryrun` | `ansible-playbook gitee-one.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-demo-init.yml` | `host` | （内部用 `PROJECT_COMPANY`、`domain_port`、`https_enabled`） | `ansible-playbook gitee-demo-init.yml -e host=<domain>` |
| `gitee-apps.yml` | `namespace` `host` | — | 不单独跑 |
| `gitee-code.yml` | `namespace` `host` `gitee_code_local_path` | `code_search_enabled`、`deploy_gitee_*`（走 deploy-config） | `ansible-playbook gitee-code.yml -e namespace=<ns> -e host=<domain> -e gitee_code_local_path=false` |
| `gitee-scan.yml` | `namespace` `host` | — | `ansible-playbook gitee-scan.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-sca.yml` | `namespace` `host` | **`sca_install` 未定义 → 会失败** | 不部署 |
| `gitee-jobcenter.yml` | `namespace` `host` | — | `ansible-playbook gitee-jobcenter.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-pipe.yml` | `namespace` `host` | — | `ansible-playbook gitee-pipe.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-opera.yml` | `namespace` `host` | — | `ansible-playbook gitee-opera.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-jobcenter-tekton.yml` | `namespace`(=tekton) `host` `minio_k8s_namespace` | — | `ansible-playbook gitee-jobcenter-tekton.yml -e namespace=tekton -e minio_k8s_namespace=<ns> -e host=<domain>` |
| `gitee-wiki.yml` | `namespace` `host` | `-e gitee_code_local_path=false -e extend_host=<domain>`（deploy_onekey 这么传，playbook 本身没这两个 prompt） | `ansible-playbook gitee-wiki.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-office.yml` | `namespace` `host` | — | `ansible-playbook gitee-office.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-insight.yml` | `namespace` | `host` 非必需（`gitee-insight.yml:8-11` 只 prompt namespace） | `ansible-playbook gitee-insight.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-team.yml` | `namespace` `host` | — | `ansible-playbook gitee-team.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-repo.yml` | `namespace` `host` | — | `ansible-playbook gitee-repo.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-gid.yml` | `namespace` `host` | — | `ansible-playbook gitee-gid.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-cloudide.yml` | `namespace` `host` `gitee_cloudide_local_path` | — | `ansible-playbook gitee-cloudide.yml -e namespace=<ns> -e host=<domain> -e gitee_cloudide_local_path=false` |
| `gitee-ops.yml` | `namespace` `host` | — | `ansible-playbook gitee-ops.yml -e namespace=<ns> -e host=<domain>` |
| `gitee-sense.yml` | `namespace` `host` `middleware_namespace` | — | `ansible-playbook gitee-sense.yml -e namespace=gitee -e middleware_namespace=gitee -e host=<domain>` |
| `gitee-api-autotest.yml` | `namespace` `host` `execProduct` | — | `ansible-playbook gitee-api-autotest.yml -e namespace=<ns> -e host=<domain> -e execProduct=one,code,team,pipe,scan,opera,insight,gid,repo,wiki,ide` |
| `gitee-backup.yml` | `namespace` | — | `ansible-playbook gitee-backup.yml -e namespace=<ns>` |

### 4.3 `host` 与域名的准确语义（重要）

- **`host` = 业务访问域名或 IP，不带协议、不带端口**。
  - 模板自拼协议：`roles/gitee/gitee-one/templates/one-values.yaml.j2:7-11`（`domain: {{ host }}` 或 `{{ host }}:{{ domain_port }}`）、`roles/gitee/gitee-access-gateway/templates/gitee-access-gateway.yaml.j2:13-14`（`appDomain: {{ host }}` + `appDomainPort`）。
  - 带端口拼接的例子：`roles/gitee/gitee-api-autotest/templates/api-autotest.yaml.j2:7,14,16`（`hostUrl: {{ host }}` + `domainPort` + `protocol`）。
  - 若传 `http://x.com`，会渲染成 `http://http://x.com` → 全线 502/解析失败。
- 端口来自 `domain_port`（`group_vars/all/deploy-config.yml:166`，默认 **80**），https 时用 `https_port`（`:138`，默认 443）。
- **CloudIDE 只支持域名，不支持 IP**（`README.md:512-513`）；**其他产品 IP 也可以**（`README.md:19`："如果使用域名部署则需要进行该步骤，IP 部署则忽略"）。
- 用域名时**必须保证集群内 Pod 能解析该域名**，否则改 CoreDNS（`README.md:17-46`）。
- `extend_host` 只在 `gitee-all.yml:13-15` 是 prompt；其它 playbook 属于"传了也不报错但没用"。

### 4.4 特殊变量精确清单

| 变量 | 位置 | 作用 | 何时必须改 |
|---|---|---|---|
| `GIEE_CODE_SSH_PORT` | `deploy-config.yml:198`（默认 30004，注意拼写 `GIEE`） | code SSH 克隆端口 = 网关 NodePort | 多套环境端口冲突时；同时网关模板 `gitee-access-gateway.yaml.j2:48-50` 硬编码 30004 → **改这里还要改模板**（未确认是否需要同步，风险项） |
| `domain_port` | `:166`（80） | 网关 HTTP NodePort + 所有 domain 拼接 | 80 被占用时改成如 8080 |
| `https_enabled` / `https_port` / `http_redirect_https` | `:136-140` | https 开关 | 有证书且用 https 时 |
| `apps_create_tenant_db` | `:25`（false） | 是否建租户库 | 装 team 保持 false；不装 team 设 true |
| `INIT_DEMO_DATA_ENABLE` | `:90`（true） | demo 初始化总开关 | 生产环境改 false |
| `dataInit.demo_type` | `:102`（1） | 1 全家桶 / 2 无Team+Insight / 3 独立Team+wiki / 4 独立Code | 按售前要求 |
| `production` | `:13`（false） | 选 `*-prod.j2` values | HA/生产必须 true |
| `lite_enabled` | `:7`（false） | one/code/pipe/repo 的 Lite 版 | 客户买的是 Lite 时 |
| `db_type` | `:16`（mysql） | 主库类型（mysql/postgresql/tdsql/dm/tidb/gauss/oceanbase） | 按客户 DB |
| `objectstore_type` | `:22`（minio） | minio / s3 | 用客户 OBS/BOS 时改 s3 并配 `middleware-variable.yml:57-65` |
| `gid_db_type` / `insight_db_type` | `:18,20`（postgresql） | 集成交付/insight 优先用 pg | 一般不改 |
| `ai_install` | `:27`（true） | 是否装 gid-hermes、repo-ai（`gitee-gid.yml:18-19`、`roles/gitee/gitee-repo/tasks/main.yml:53-62`） | 不卖 AI 能力时改 false |
| `nodeport_enabled` | `:30`（false） | api-autotest 用 NodePort 还是 ClusterIP | 需要从集群外看 apitest 时改 true |
| `install` | `:4`（yes） | yes=全新装（先 helm delete），no=upgrade | 升级/改配置时改 no |
| `IPIPE_INSTALL_CRD` | `:232`（true） | 首次装 pipe 必须 true | 集群第一次装 pipe |
| `pipe_tekton_externel` / `tekton_host` | `:71,73` | tekton 在外集群时 | pipe-job 分离部署 |
| `gidDeploy` | `:75`（true） | pipe 是否开集成交付入口 | 不装 gid 时改 false |
| `gitee_code_local_path` | `:201`（false） | code 存储方式默认值 | 生产独占节点 true |
| `gitee_cloudide_local_path` | `:313`（false） | cloudide 存储方式默认值 | 生产 true |
| `REPO_TYPE` | `:324`（"NONE"） | **模板不读，死配置** | 不用改（改 `deploy_gitee_code` 才有效） |
| `cloudide_grafana_database.prometheus.*` | `:346-356` | cloudide 监控数据源 | 没有监控集群时 `enable: "0"` |

---

## 5. 前置步骤

### 5.1 环境预检（对应 `poc-checklist.md`）

```bash
# 目标服务器 shell
hostname                       # 集群内不能重名
hostname -i                    # 必须解析出本机 IP
ping -c1 ⟨domain⟩              # 业务域名可解析（IP 部署跳过）
date -R                        # 各节点时间一致
lsblk                          # /data 已挂载且容量够
grep -i search /etc/resolv.conf   # 有 search 行要注释掉，否则集群 svc 名解析会乱（poc-checklist.md:65-71）
kubectl get node               # 全部 Ready
kubectl get cs                 # 全部 Healthy（1.26 上可能已移除该子命令）
kubectl -n kube-system get pod # 全部 Running
kubectl top node               # CPU/内存 < 85%
```

### 5.2 license（`gitee-license.yml`）

- 作用：在 `hosts.example` 的 `[license_server]` 主机上装 `/usr/local/bin/gitee-license` + systemd 单元 `gitee-license`（`roles/license-server/tasks/main.yml:1-30`、`roles/license-server/templates/gitee-license.service.j2:6-8`）。
- 端口来自 `group_vars/all/application-images.yml:98-103`：web 62136 / rpc 62135 / agent 61234 / agent_https 60443。
- **必须先 `-e`/改文件把 `GITEE_LICENSE_SERVER_HOST` 设成这台机器 IP**（`deploy-config.yml:44`），one 会用它在 ns 里建同名 `Service`+`Endpoints`（`roles/gitee/gitee-one/templates/license-service.yaml.j2:26-45`）。
- 单机最小：`[kubectl]` 与 `[license_server]` 填**同一个 IP**（`hosts.example:1-6`；`README.md:111-125`）。
- 安装完自检：`systemctl is-active gitee-license && systemctl is-enabled gitee-license`（`roles/license-server/tasks/main.yml:31-37`）。
- **license 不激活的后果**：`README.md:699-701`（自动化批量异常、setup 阶段报"空间数量已超出限制"）。

### 5.3 命名空间与网关（`gitee-ns.yml` + `gitee-access-gateway.yml`）

`gitee-ns.yml` 做 4 件事（`roles/gitee/gitee-namespace/tasks/main.yml`）：

1. `kubectl create ns <ns>`（`:1-4`，`ignore_errors`，幂等）
2. apply `namespace-rbac.yaml`（`:6-12`）
3. `kubectl create secret docker-registry <K8S_IMAGE_SECRET>` 用 `runtime_registry` 账号密码（`:14-17`）→ 默认 secret 名 `osc-nexus-hub`（`deploy-config.yml:178`）
4. 建 `pipe-kubeconfig` configmap（`:19-22`，pipe 用它建资源）

`gitee-access-gateway.yml` 做 5 件事（`roles/gitee/gitee-access-gateway/tasks/main.yaml`）：

1. 给所有 control-plane 节点打 `gitee/gitee.access-gateway=true`（`:24-43`）
2. `https_enabled` 时建 tls secret（`:45-52`）
3. 装 `gitee-access-gateway` chart（`:54-62`）→ 起 NodePort：HTTP `domain_port`、HTTPS `https_port`、ssh 30004、grpc 30006（模板 `gitee-access-gateway.yaml.j2:37-54`）
4. 等 ready 副本（`:64-76`）
5. 装 `prometheus-nginx-exporter`（`:78-86`）

⚠️ 必须先 ns 后 gateway（gateway 模板里 `ssl_secret_name` 指向 ns 内的 secret，`:20`）。⚠️ 80/443/30004/30006 都是 NodePort，**多套环境必查端口占用**（`README.md:68-70`）。

### 5.4 中间件（可选）

- 容器化：`middleware-container.yml` 依次装 mysql-multi-master → postgresql → elasticsearch → minio → redis-ha → kafka → litellm（`:12-19`，seaweedfs-container 被注释）。
- 物理机 SeaweedFS：`middleware-systemd.yml`（hosts=`swfs_server`，`:3`）→ `middleware-systemd-tools.yml` → 把 `middleware-variable.yml` 的 `minio.external` 改 true（`README.md:329-364`）。
- **正常情况下不需要单独跑**：各产品 role 的 `meta` 已经声明中间件依赖，`external: false` 时自动装。真正需要单独跑的场景=① 想先集中铺好中间件再装产品；② 用 SeaweedFS 替换 Minio；③ 外置 DB/对象存储（此时把对应 `external` 改 true，并在 ns 里建同名的 Service/Endpoints，`README.md:232-304`、现成 yaml 在 `files/yamls/`）。

### 5.5 demo 初始化（`gitee-demo-init.yml`）

- **必须在 one 全部 Pod Running 之后**（`README.md:424-430`）。
- 逻辑：先 `GET {scheme}://{host}[:port]/apps/api/v1/tenant/ready/osc`（`roles/gitee/gitee-demo-init/tasks/main.yaml:30-41`，60 次×30s），200 才继续；然后遍历 `roles/gitee/gitee-demo-init/files/*.zip` 上传到 `/apps/api/v1/apps/deploy`，再订阅并配环境变量（`install_app_plugins.yaml`、`subscribe_app_plugins.yaml`）。
- 成功标志日志：`plugin: datomate version 0.0.19 subscribe status is True`（`README.md:432-436`；注意 defaults 里版本是 `1.0.30`，`roles/gitee/gitee-demo-init/defaults/main.yml:17`，日志里的版本号以实际为准）。
- ⚠️ **本仓库 sparse checkout 不含 `*.zip`**（`.git/info/sparse-checkout` 排除 zip）→ 分析副本里 `roles/gitee/gitee-demo-init/files/` 不存在，真实现场包里有 `datomate_1.0.30.zip`。若用分析副本跑 demo，会"零插件成功"，属于假成功。

### 5.6 `node_label_and_taint.yml` 适用场景

- **单机 POC：跳过**（`README.md:130`、`hosts.example:12`）。
- HA / 产品独占节点时：先改 `deploy-config.yml` 的 `production: true`，再跑。它给这些组打标签+污点：`middleware.redis/kafka/elasticsearch/litellm/minio/seaweedfs`、`code_granite_storage_0/1`、`pipe-tekton`、`code-search-0`、`code-xtreme-code-genut`、`ide-workspace`、`gitee-repo`、`gitee-ai`（`node_label_and_taint.yml:4-116`）。
- 单机时这些组为空 → loop 空转，不会报错（Ansible 未定义 group 视为空列表），但**没有任何收益**。

---

## 6. 离线制品处理

### 6.1 目录与职责（澄清一个常见误解）

- `offline_package/generate_chart.sh` 和 `offline_package/generate_image.sh` **不是现场脚本**，是**产研打离线包用的**：前者扫 `group_vars/**/vars.yml` 生成 chart 清单（`generate_chart.sh:29-49`）；后者按 `images/cloudide.list` 回写 cloudide values 模板里的镜像 tag（`generate_image.sh:160-206`）。
- 现场离线部署**不需要跑它们**，只需要 §6.2 的 3 条命令。
- 真正的离线制品：`images/*.list`（23 个清单，示例 `images/one.list:1-24`）+ chart `.tgz`。离线包里被打成两个 tar：`gitee-ansible-playbook-<ver>.tar.gz`（代码）和 `gitee-ansible-artifacts-<ver>.tar.gz`（镜像 + chart）。
- `offline-installed.yml` 与离线制品无关：它只是把 `ansible/kubernetes-core-1.1.1.tar.gz` 拷到 `{{ install_dir }}/ansible/plugins/` 再 `ansible-galaxy collection install`（`offline-installed.yml:1-11`）。⚠️ 该 tgz 在 sparse checkout 里没下载，且 `group_vars/all/deploy-config.yml:159` 的 `install_dir: ~/gitee-deploy` 与 gitee-ansible 自己所在 `/data/gitee-ansible` 不同 —— **路径是否对得上未确认**，仅在容器缺 `kubernetes.core` collection 时才需要它。
- 两处"死代码"（agent 不必找、也不必跑）：
  - `roles/common/tasks/push-images.yml`：按 `groups['registry']` 做 docker load/tag/push，但**整个仓库没有任何 playbook include 它**（grep 无引用）；其依赖的 `local_registry: "{{ groups.registry[0] }}:{{ registry_port }}"`（`roles/common/vars/main.yml:2`）在 `hosts.example` 里**没有 `[registry]` 组**。镜像导入应该由 one-ansible 侧完成，不靠这个 task。
  - `roles/gitee/gitee-access-gateway/templates/gitee-ssl-certs-secret.yaml.j2`：引用 `ssl_public_key_encode`，但只有被注释掉的 acl task 会用；真正建 tls secret 的是 `tasks/main.yaml:45-52` 的 `kubectl create secret tls`。

### 6.2 7.2.0 的准确命令（`README.md:74-101`，逐字）

```bash
# ① 解压到 one-ansible 同级目录（即 /data）
cd /data
tar xvf gitee-ansible-playbook-⟨ver⟩.tar.gz      # 得到 /data/gitee-ansible
tar xvf gitee-ansible-artifacts-⟨ver⟩.tar.gz     # 镜像 + chart 追加进本地仓库
# 重启 ansible 容器让它看到新代码/新 hosts
nerdctl restart ansible_deploy

# ② 重建 chart 仓库索引 + 重启镜像仓库
cd /data                                          # 默认安装数据目录
mkdir chart_tmp && mv chartmuseum/*.tgz chart_tmp/
chartmuseum_url=$(helm repo list | grep local-chartmuseum | awk '{print $2}')   # 形如 http://⟨ip⟩:32080
for chart in chart_tmp/*.tgz; do curl --data-binary "@$chart" ${chartmuseum_url}/api/charts; done  # 返回 {"saved":true} 表示成功
systemctl restart docker-registry.service
```

要点：

- chartmuseum 数据目录 `/data/chartmuseum`、容器端口 38080、NodePort 32080（one-ansible 侧：`group_vars/all.yml:51,53,55,57`）。
- `chartmuseum_url` 从 `helm repo list` 里取，是因为离线时 `chart_registry: local-chartmuseum` 已被 one-ansible 注册（one-ansible `setup.sh:351-353`）。
- 镜像仓库 systemd 单元名为 `docker-registry.service`（**7.1.x/HA 旧文档写的是 `docker-distribution`，`README_HA.md:99`，已过时**）。
- 上面前提是"artifacts 包会把 `*.tgz` 落到 `/data/chartmuseum/`、把镜像 tar 落到镜像仓库目录"。artifacts 包内部布局仓库内没有说明 → **未确认**；如果 `mv` 报 `No such file`，先在解压后的目录里 `find / -name '*.tgz' -maxdepth 4` 定位。

### 6.3 离线需要改的 deploy-config 变量

| 变量 | 在线值 | 离线值 | 依据 |
|---|---|---|---|
| `runtime_registry` | `docker-hub.gitee.work` | `hub.gitee.local:5000`（one-ansible 离线强制值） | `deploy-config.yml:35`；one-ansible `setup.sh:366`、`group_vars/all.yml:41` |
| `runtime_registry_user/password` | `gitee/gitee` | 本地 registry 无认证 → 随便填（secret 只是占位） | `deploy-config.yml:36-37`；`roles/gitee/gitee-namespace/tasks/main.yml:16` |
| `chart_registry` | `osc-nexus` | `local-chartmuseum` | `deploy-config.yml:39`；`README.md:167,194` |
| `GITEE_LICENSE_SERVER_HOST` | 任意 | 本机 IP | `deploy-config.yml:44` |
| | | | |
| **`runtime_registry_server`** | **不存在于 gitee-ansible** | — | 该变量属于 **one-ansible** 的 `group_vars/all.yml:38`（用于写 `/etc/hosts`：`roles/common/tasks/set-hosts.yml:23`）。**gitee-ansible 里 grep 不到，不要去找。** |

一次性 sed（容器内执行，最省事）：

```bash
# ansible 容器内 /data/gitee-ansible
sed -i 's@^runtime_registry:.*@runtime_registry: hub.gitee.local:5000@'   group_vars/all/deploy-config.yml
sed -i 's@^chart_registry:.*@chart_registry: local-chartmuseum@'          group_vars/all/deploy-config.yml
sed -i 's@^GITEE_LICENSE_SERVER_HOST.*@GITEE_LICENSE_SERVER_HOST: ⟨license_ip⟩@' group_vars/all/deploy-config.yml
```

### 6.4 离线自检

```bash
# 目标服务器 shell
curl -s http://⟨master-ip⟩:32080/health                 # chartmuseum 存活（期望 200）
helm repo list | grep -E 'local-chartmuseum|osc-nexus'  # 期望 local-chartmuseum http://⟨master-ip⟩:32080
helm search repo local-chartmuseum/gitee-one -l | head  # 期望能看到 7.2.0-RELEASE-14
nerdctl exec ansible_deploy /bin/sh -c 'curl -s -o /dev/null -w "%{http_code}\n" http://hub.gitee.local:5000/v2/'   # 期望 200/401
```

---

## 7. `deploy-config.yml` 关键变量表 + group_vars 其它文件

### 7.1 `group_vars/all/deploy-config.yml`（357 行，分"常用"1-147 / "非常用"149-357）

| 行 | 变量 | 默认值 | 含义 | 何时必须改 |
|---|---|---|---|---|
| 4 | `install` | `yes` | yes=全新装（先 helm delete 再 install），no=helm upgrade | 二次调整配置时改 `no`，否则会删了重装 |
| 7 | `lite_enabled` | `false` | Lite 版（one/code/pipe/repo） | 客户是 Lite |
| 10 | `deploy_language` | `zh-CN` | zh-CN / en-US | 海外客户 |
| 13 | `production` | `false` | 选 `*-prod.j2` values；HA | 生产/HA |
| 16 | `db_type` | `mysql` | mysql/postgresql/tdsql/dm/tidb/gauss/oceanbase | 按客户 DB |
| 18 | `gid_db_type` | `postgresql` | 集成交付优先 pg | 一般不改 |
| 20 | `insight_db_type` | `postgresql` | insight 优先 pg | 一般不改 |
| 22 | `objectstore_type` | `minio` | minio / s3 | 用客户对象存储 |
| 25 | `apps_create_tenant_db` | `false` | 应用中心是否建租户库 | 装 team=false，否则 true |
| 27 | `ai_install` | `true` | 装 gid-hermes / repo-ai | 不卖 AI 改 false |
| 30 | `nodeport_enabled` | `false` | api-autotest svc 类型（模板 `api-autotest.yaml.j2:42-57`，NodePort 32500） | 需要外部访问 apitest 报告页 |
| 35-37 | `runtime_registry` / `_user` / `_password` | `docker-hub.gitee.work` / `gitee` / `gitee` | 镜像仓库 + 建 imagePullSecret 用 | **离线必改** |
| 39 | `chart_registry` | `osc-nexus` | helm repo 名（也可填任意已 `helm repo add` 的名字） | **离线改 `local-chartmuseum`** |
| 44 | `GITEE_LICENSE_SERVER_HOST` | `192.168.48.19` | license 服务 IP，写入 one 的 Endpoints | **必改** |
| 49-53 | `deploy_gitee_proxima` / `_pipe` / `_scan` / `_insight`、`code_search_enabled` | 全 `true` | code 打开对应子产品功能开关 | 按实际部署清单关掉没装的产品（否则 UI 有入口但 404） |
| 54-59 | `deploy_gitee_project`、`code_jenkins_*` | false / admin / <default-jenkins-password> / http://192.168.80.50 / 48080 | code 对接 project/Jenkins | 一般不启用 |
| 61 | `code_root_oauth_token` | 固定串 | 内部服务鉴权 | 不改 |
| 64-66 | `code_gitaly_replica_count.poc/prod` | 1 / 1 | Gitaly 分片数 | 性能场景 |
| 71 | `pipe_tekton_externel` | `false` | tekton 是否在别的集群 | pipe-job 分离 |
| 73 | `tekton_host` | `192.168.48.19` | tekton 集群 master/VIP（不带协议） | 外置 tekton 时 |
| 75 | `gidDeploy` | `true` | 是否开集成交付 | 不装 gid 改 false |
| 76-77 | `gidCompanyUuids` / `gidProxyHost` | `osc` / `192.168.48.19` | 显示集成交付入口的租户、下载代理机 | 按现场 |
| 79-83 | `artifactUrl` / `artifactUsername` / `artifactPassword` / `artifactApiPrefix` | `"{{ host }}"` / `osc-admin` / `<demo-admin-password>` / `repo` | 制品库地址（只能 http[s]://ip 或域名，不能 svc 地址） | 独立部署 repo 时 prefix 改 `artifactory` |
| 85 | `pipe_plugin_dir` | `/data/pipe_plugins` | pipe 插件目录 | 一般不改 |
| 90 | `INIT_DEMO_DATA_ENABLE` | `true` | demo 总开关 | 生产 false |
| 92-124 | `dataInit.*` | `enterprise_uuid: osc`、`demo_type: 1`、`username: osc-admin`、`password: <demo-admin-password>`、`report_host: docker-hub.gitee.work` 等 | demo 数据初始化参数（`report_host` 是 demo 流水线用的镜像仓库） | **离线时 `report_host` 也要改本地仓库** |
| 129 | `execProduct` | `"pipe,scan,one,code,repo,wiki,opera,insight,team"` | 默认自动化范围 | 可被 `-e` 覆盖 |
| 131 | `oneApiFlag` | `one` | one 接口前缀 | 不改 |
| 136-144 | `https_enabled` / `https_port` / `http_redirect_https` / `ssl_certificate_secret_name` / `proxima_ssl_certificate_secret_name` | false / 443 / true / gitee-tls-credential / gitee-proxima-tls-credential | https | 用 https 时 |
| 152-153 | `chart_dryrun` / `chart_dir` | false / `~/gitee-ansible/files/tmp` | 只导出 chart 不装 | 调试 |
| 155 | `dryrun` | `no` | 只渲染 yaml 不安装 | 调试 |
| 157 | `debug` | `no` | 打印 helm template stdout | 调试 |
| 159 | `install_dir` | `~/gitee-deploy` | values 文件/中间件 values 落地目录 | 一般不改 |
| 165-167 | `host` / `domain_port` / `DOMAIN` | `ipipe.dev.gitee.work` / 80 / `{{ host }}` | host 会被 `-e` 覆盖；`domain_port` 决定所有 domain 拼接与网关 NodePort | 端口冲突时改 `domain_port` |
| 169-172 | `images_pull_list` / `release_registry` / `registry_port` / `K8S_DNS_SERVER` | middleweare_images / docker-hub.gitee.work / 5000 / kube-dns | 打包与集群内 DNS | 不改 |
| 177-182 | `STORAGECLASS` / `K8S_IMAGE_SECRET` / `STORAGECLASS_SECONDARY` / `STORAGECLASS_LOCAL` / `STORAGECLASS_DELETE` / `STORAGECLASS_LOCAL_DELETE` | `managed-nfs-storage` / `osc-nexus-hub` / 同上 / `local-path` / `managed-nfs-storage-delete` / `local-path-delete` | 存储类 + 拉镜像 secret 名 | **必须与 one-ansible 建出的 SC 名一致**（one-ansible 默认 managed-nfs-storage / local-path） |
| 184 | `swfs_data_dir` | `/data/seaweedfs` | SeaweedFS 物理目录 | 不改 |
| 186-192 | `skywalking.enable` 等 | false | APM | 不改 |
| 197-198 | `GIEE_CODE_PORT` / `GIEE_CODE_SSH_PORT` | 3000 / 30004 | code 端口 | 见 §4.4 风险 |
| 200-201 | `gitee_code_distrubte` / `gitee_code_local_path` | yes / false | code 分布式/存储 | code 独占节点 true |
| 204-227 | `gitee_code_settings.*` | 灾备/jira/feature_probe 全关 | code 扩展 | 一般不改 |
| 232 | `IPIPE_INSTALL_CRD` | `true` | 首装 pipe 必须 true | 首次安装 |
| 234 | `POD_CONTAINER_PATH` | `/data/docker/containers/` | filebeat 采集 | containerd 环境可能需改（未确认） |
| 236 | `jobCenter_enable` | `true` | 是否装插件中心 | 不改 |
| 239-244 | `pipeSvcEndpoint` / `jobCenterSvcEndpoint` / `pipe_card` | `gitee-ipipe-pipeline` / `gitee-ipipe-jobcenter` / `proxima` | 同 ns 写 svc 名，跨 ns 写 `svc.ns.svc.cluster.local` | pipe/jobcenter 分 ns 部署时 |
| 247-254 | `jfrogUsername/Password/AccessToken/Arm*`、`jfrogAddress` | 内置 token / `http://192.168.48.19:32768` | jfrog 制品 | 用客户 jfrog |
| 259-261 | `vs_enable` / `vs_namespace` | false / 空 | 是否部署 Istio VS | 7.2.0 走网关路由缓存，默认关 |
| 268 | `tekton_install_crd` | `true` | 首装 tekton | 首次 |
| 269-271 | `ts_minio_host` / `ts_minio_port` | `{{ host }}` / 31900 | tekton 访问 minio | minio NodePort 冲突时 |
| 273 | `redis_scheme` | `sentinel` | single / sentinel | 外置 redis 单机时 |
| 275-282 | `mavenUsername/Password`、`hostAliasesIp`、`hostAliasesHostnames` | admin/admin/127.0.0.1/foo.local | tekton hostAliases（自定义域名必须配） | 自定义域名场景 |
| 286-291 | `gitee_repo_settings.front.menu/deploy`、`gitee_repo_host_path` | true/false、`/data/gitee-repo-storage` | repo 菜单/部署方式/hostPath | 一般不改 |
| 295-300 | `opera.sa_manage_server_grpc_port`、`opera.database.sa` | 30006、`sa_server` | opera gRPC 端口（与网关 NodePort 30006 对应） | 端口冲突时两处都要改 |
| 303-304 | `ARTIFACT_DOWNLOAD_HOST/ENDPOINT` | `osc.gitee.work:50830` | 制品下载 | 一般不用 |
| 307-309 | `PROJECT_COMPANY` / `_OWNER_USER` / `_OWNER_USER_EMAIL` | `osc` / `osc-admin` / `osc@osc.com` | 默认租户 | demo 用 |
| 312-313 | `deploy_gitee_code` / `gitee_cloudide_local_path` | true / false | cloudide 关联 code + 存储方式 | cloudide 必看 |
| 314-344 | `gitee_cloudide_settings.*` | `idenamespace: ide`、`gatewayIp: 192.168.48.19`、`deployEnvType: OSC`、`REPO_TYPE: NONE`(无效)、`multiCluster: master` 等 | cloudide 参数 | `gatewayIp` 必改；`idenamespace` 客户限制空间时改 |
| 346-356 | `cloudide_grafana_database.prometheus.*` | enable `"1"`、PROM/vmselect 8481 | cloudide 监控 | 无监控改 `"0"` |

### 7.2 group_vars 其它文件

| 文件 | 作用 | 什么时候要改 |
|---|---|---|
| `middleware-variable.yml`（210 行） | 中间件连接信息：`middleware.{redis,kafka,minio,s3,elasticsearch,clickhouse,mongodb,weaviate,mysql,postgresql,pgvector,tdsql,dm,tidb,gauss,oceanbase,litellm}`，每项都有 `external`；`:204-210` 的 `active_db_middleware` 按 `db_type` 自动选中当前库 | 外置 DB/对象存储/ES/Kafka 时把对应 `external: true` 并改 host/port/账号（`README.md:232-253`）；用客户 S3 时改 `s3.*` |
| `middleware-secret.yml`（91 行） | 所有中间件密码（redis/minio/kafka/es/mysql/pg/pgvector/tdsql/dm/tidb/gauss/oceanbase/litellm） | 客户要求改密码时；**必须与已部署的中间件一致**，改错会导致全产品连不上 |
| `middleware-images.yml`（17KB） | 离线打包用的中间件镜像清单 | 现场不改（产研维护） |
| `application-images.yml`（120 行） | 各产品 service 名 + 网关账号 + license 端口（`:98-103`）+ cloudide service 名（`:119`） | 几乎不改；`api_gateway.username/password`（`:6-7`）用于 gid-hermes 注册路由 |
| `db_name.yml`（63 行） | 所有库名 `gitee_devops_*`；`db_name_base` 在 `:1` | 客户要求库名前缀不同时改 `db_name_base` 一处即可 |
| `bucket_name.yml`（39 行） | 所有桶名 `gitee-devops-*`；`bucket_name_base` 在 `:1` | 同上 |
| `db_adapter.yml`（37 行） | `db_type` → code 各服务的 adapter 映射 | 不改 |

---

## 8. `hosts.example` 与 inventory

`ansible.cfg:3` 写死 `inventory = hosts.example`，`ansible.cfg:6` 写死私钥路径。组含义（`hosts.example` 全文，`:1-73`）：

| 组 | 行 | 含义 | 单机 POC |
|---|---|---|---|
| `[kubectl]` | 1-3 | kubectl 所在机，一般首个 master；所有 `hosts: kubectl` 的 playbook 在这台执行 | **必填 1 个 IP** |
| `[license_server]` | 5-6 | license 服务机（`gitee-license.yml` 在这里 systemd 安装） | **必填，单机填同 IP** |
| `[swfs_server]` | 8-10 | 物理 SeaweedFS 机（`middleware-systemd.yml`） | 用 Minio 则留空/注释 |
| `[middleware.redis]` `[middleware.kafka]` `[middleware.elasticsearch]` `[middleware.litellm]` `[middleware.minio]` `[middleware.seaweedfs]` | 13-42 | HA 时中间件独占节点，配合 `node_label_and_taint.yml` | 不填 |
| `[code_granite_storage_0]` `[code_granite_storage_1]` | 44-54 | code Gitaly 分片独占节点（每分片一组） | 不填 |
| `[pipe-tekton]` | 56-57 | tekton 独占节点（打 `gitee/pipe.tekton=true`） | 不填 |
| `[code-search-0]` | 59-61 | code search 独占节点 | 不填 |
| `[code-xtreme-code-genut]` | 63-64 | code GenUT 独占节点 | 不填 |
| `[ide-workspace]` | 66-67 | cloudide 工作空间专用节点（打 `gitee-ide=true`+taint） | 不填（单机共享即可） |
| `[gitee-repo]` | 69-70 | repo 独占节点（打 `gitee/repo.service=true`） | 不填 |
| `[gitee-ai]` | 72-73 | AI(dify) 节点（打 `gitee/ai.dify=true`，**无 taint**） | 不填 |

**最小单机 inventory（可直接替换 hosts.example 内容）**：

```ini
[kubectl]
⟨server_ip⟩

[license_server]
⟨server_ip⟩
```

注意：`hosts.example` 里用 `;` 注释（`:2,6,10...`），Ansible 只认 `#`，所以那些行会被当成主机名 → 可能出现 "Could not match supplied host pattern"/解析告警。**agent 生成 inventory 时用 `#` 或直接删掉无用组**。

---

## 9. 验证与排障

### 9.1 部署后验证（按产品粒度）

```bash
# 目标服务器 shell
NS=⟨ns⟩
kubectl get ns $NS
kubectl -n $NS get pods -o wide                 # 全部 Running / Completed；Completed 是 Job（*-init/*-database-init 正常）
kubectl -n $NS get pods | grep -Ev 'Running|Completed'   # 期望空
helm list -n $NS                                # 每个产品应有 deployed 的 release
kubectl -n $NS get svc                          # 看 access-gateway / api-gateway / 各 NodePort
kubectl -n $NS get deploy,sts                   # READY 列 == DESIRED
kubectl -n $NS get events --sort-by=.lastTimestamp | tail -30
```

各产品应有 release 名（`roles/**/tasks` 里的 `release_name`）：

| 产品 | release 名 |
|---|---|
| one | `gitee-one-database-init`、`gitee-one-liquibase-init`、`gitee-one-logs`、`gitee-keycloak`、`gitee-one`、`gitee-base`、`gitee-user-sync`、`gitee-one-init-tasks`、`gitee-one-mcp` |
| 入口/网关 | `gitee-access-gateway`、`gitee-access-gateway-prometheus-exporter`、`gitee-api-gateway` |
| code | `gitee-code-database-init`、`gitee-code`、`gitee-code-search`(可选)、`gitee-code-translator`、`gitee-code-mcp`、`gitee-code-runtime-job` |
| scan/sca | `gitee-scan-database-init`、`gitee-scan` / `gitee-sca-init`、`gitee-sca` |
| pipe 链 | `gitee-pipe-baseapp`、`gitee-file-server-database-init`、`gitee-file-server`、`gitee-pipe-database-init`、`gitee-ipipe`、`gitee-pipe-dispatch` |
| opera | `gitee-log-gateway-init`、`gitee-log-server`、`gitee-opera-database-init`、`gitee-opera`、`gitee-clickhouse-operator`、`gitee-clickhouse` |
| wiki/office | `gitee-wiki`、`gitee-wiki-help`、`wiki-content-engine`、`gitee-office` |
| insight/team/repo | `gitee-insight` / `gitee-proxima` / `gitee-repo-initialize`、`gitee-repo`、`gitee-repo-database-data-init`、`gitee-repo-ai` |
| gid | `gitee-integrated-delivery-init`、`gitee-integrated-delivery`、`gitee-gid-demo-init`、`gitee-gid-hermes-init`、`gitee-gid-hermes` |
| cloudide | `gitee-cloudide-init-data`、`gitee-cloudide`、`gitee-cloudide-grafana` |
| ops/sense/backup | `gitee-ops-database-init`、`gitee-ops-center` / `gitee-sense-database-init`、`gitee-sense` / `gitee-backup`(manifest) |

### 9.2 访问验证

```bash
# 目标服务器 shell
NS=⟨ns⟩; DOMAIN=⟨domain⟩; PORT=⟨80 或 domain_port⟩
kubectl -n $NS get svc gitee-access-gateway -o jsonpath='{.spec.ports[*].nodePort}'; echo
curl -sS -o /dev/null -w '%{http_code}\n' http://$DOMAIN:$PORT/            # 期望 200/302（落地 one 前端）
curl -sS -o /dev/null -w '%{http_code}\n' http://$DOMAIN:$PORT/apps/api/v1/tenant/ready/osc   # demo/apps 健康检查口径（demo-init 用的就是这个）
curl -sS -o /dev/null -w '%{http_code}\n' -u gateway-admin:<default-jenkins-password> http://⟨gateway-cluster-ip⟩:8080/api/admin/routes   # 需要先 port-forward
kubectl -n $NS port-forward svc/gitee-api-gateway 8080:8080
```

- 登录账号：默认租户 `osc`、超管 `osc-admin` / `<demo-admin-password>`（`deploy-config.yml:94,106-107`）。
- 网关默认账号：`gateway-admin` / `<default-jenkins-password>`（`group_vars/all/application-images.yml:6-7`）。
- **其它接口路径未确认**：仓库内没有接口清单，唯一确定可用的探活是 `apps_health_path = /apps/api/v1/tenant/ready/`（`roles/gitee/gitee-demo-init/defaults/main.yml:8`）。

### 9.3 Pod 状态口径

- 正常：`Running`（1/1 或 N/N）和 `Completed`（Job/Pod 完成，如 `*-database-init`、`*-liquibase-init`、`gitee-repo-initialize`）。
- 异常：`Pending`（节点/存储/污点）、`ImagePullBackOff`（镜像仓库地址或 secret 错）、`CrashLoopBackOff`（依赖未就绪，如 one 等 DB）、`Init:Error`、`Evicted`。
- README 给的一键清异常 Pod（`README.md:625-630`）：

```bash
export ns=⟨ns⟩
kubectl -n $ns get pod | egrep -v "(NAME|Running|Completed)" | awk '{print $1}' | xargs kubectl -n $ns delete pod
```

### 9.4 排障动作

```bash
kubectl -n $NS describe pod ⟨pod⟩                 # Events 段最有用
kubectl -n $NS logs ⟨pod⟩ --tail=200
kubectl -n $NS logs ⟨pod⟩ -p                      # 上一个容器实例
kubectl -n $NS get job,pod | grep -E 'init|liquibase'
kubectl -n kube-system logs deploy/coredns --tail=50   # 域名解析问题
journalctl -u kubelet -n 200                      # 节点级（docs/troubleshoot/README.md:3-5）
tail -f /data/gitee-ansible/log/ansible.log       # ansible 全量日志（ansible.cfg:12）
```

已知具体故障与处置（都在 README 里）：

| 现象 | 原因 | 处置 | 出处 |
|---|---|---|---|
| TEAM 页面反复刷新 | 路由优先级 | 旧办法：重建 one 的 Istio VS（7.2.0 已由 `finalize-navigation` 自动处理，若仍异常见下） | `README_HA.md:545,565-575` |
| one 里激活了 license 但子产品没激活 | redis 缓存 | 进 `gitee-redis-0`，`redis-cli -a ⟨pw⟩` → `select 2` → `del LICENSE:SERVER_INFO` | `README_HA.md:595-613` |
| one 报 `DATABASECHANGELOG` 无主键 | 库残留 | 手工建表（SQL 见原文） | `README_HA.md:615-637` |
| code 无统计、无 pipe webhook | sidekiq 没起 | `kubectl -n $NS rollout restart deployment gitee-code-rails gitee-code-sidekiq` | `README_HA.md:639-643` |
| pipe demo 流水线主机插件一直跑 | redis svc 名不对 | 改 `cm conf-pipe-demo-configmap` 里 `redis.host` 为 `gitee-redis-master` | `README_HA.md:645-653` |
| cloudide 页面/接口异常 | 无监控 | `cloudide_grafana_database.prometheus.enable: "0"` | `README.md:529-536` |
| ns 卡 Terminating | finalizers | `kubectl get ns <ns> -o json > tmp.json` → 清 `spec.finalizers` → `kubectl proxy` → `curl -X PUT .../finalize` | `docs/troubleshoot/ns_terminating.md:1-54` |
| 卸载 opera | clickhouse 两个 release | 先 `helm uninstall gitee-clickhouse`，等只剩 log-server + operator，再 uninstall operator | `README.md:634-652` |

### 9.5 卸载（`README.md:654-695`）

```bash
helm list -n ⟨ns⟩                                   # 查 release
helm uninstall ⟨release⟩ -n ⟨ns⟩                    # 单产品
# 全量
helm list -n ⟨ns⟩ | awk '{print $1}' | grep -v NAME | xargs helm uninstall -n ⟨ns⟩
helm list -n tekton | awk '{print $1}' | grep -v NAME | xargs helm uninstall -n tekton
kubectl patch ClickHouseInstallation/gitee-clickhouse -p '{"metadata":{"finalizers":[]}}' --type=merge -n ⟨ns⟩
kubectl delete ns ⟨ns⟩ tekton tekton-resolvers ide
```
⚠️ pvc 不会自动删；本地数据默认在 NFS 节点 `/data/nfs-fileshare/`（`README.md:670,695`）。⚠️ **装过 pipe 不能直接删 ns，要先 helm delete**（`README.md:66`）。

---

## 10. 常见坑（README 明确写的 + 代码里挖出来的）

### 10.1 README 明确写的

1. **域名必须集群内可解析**，否则改 CoreDNS `hosts` 块并 `rollout restart deploy coredns`（`README.md:17-46`）。
2. **https 证书**必须公信机构签发，自签需产研适配；路径固定 `files/ssl_certs/tls.crt|tls.key`（`README.md:48-61`）；CloudIDE 额外要 `wildcardtls.crt|key`（`files/ssl_certs/README.md`）。证书 DNS 自检：`cat tls.crt | openssl x509 -text | grep DNS | cut -d: -f 2`（`README.md:52`）。
3. **NodePort 冲突**：多套环境必须 telnet 测（例 code ssh `30004`，值在 `GIEE_CODE_SSH_PORT`）（`README.md:68-70`）。
4. **pipe 不能直接删 ns**（全局用户角色），要先 helm delete（`README.md:66`）。
5. **pipe-job 集群分离**时 tekton 必须用主集群镜像仓库，或保证镜像源一致（`README.md:67`）。
6. **K8s 版本 1.26**（`README.md:65`）。
7. **license 未激活会让自动化批量失败**（`README.md:699-701`）。
8. **自动化期间禁止切租户、禁止中途停止/重跑**（`README.md:703-706`）。
9. **demo 初始化必须在 one Pod 全 Running 之后**（`README.md:426`）。
10. **insight demo 数据时间窗**固定 2022-12-01~2023-03-31，画像类次日才有数（`README.md:563-569`）。
11. **cloudide 只支持域名 + 只支持 x86**（`README.md:512-513`；`README_HA.md:466`）。
12. **team 必须 `apps_create_tenant_db: false`**（`README.md:573`）。

### 10.2 代码里挖出来的坑（README 没写）

1. **重跑=删除重装**：`roles/common/tasks/helm-install-application.yml:33-59` → 已存在 `helm delete` + 7s 等待 + `helm install`。要"只改配置"必须把 `install: no`。
2. **`gitee-all.yml` 缺 role 必然失败**（§3.1）；`gitee-sca.yml` 缺 `sca_install` 变量必然失败；`gitee-certificate-management.yml` 自己标注废弃。
3. **`node_label_and_taint.yml` 单机无意义**，且如果 `production: true` 但 inventory 空组 → 打标签空转（不会报错，但 HA 会漏打）。
4. **`gitee-ns.yml` 里的 secret 名固定** `osc-nexus-hub`（`deploy-config.yml:178`）；如果 one-ansible 建的是别的名字，所有 Pod 都 `ImagePullBackOff`。
5. **`STORAGECLASS*` 六个变量必须与 one-ansible 实际建的 SC 名一致**，否则 PVC Pending（`deploy-config.yml:177-182`）。one-ansible 默认 `managed-nfs-storage`、`local-path`（one-ansible `group_vars/all.yml`）。
6. **`REPO_TYPE` 是死配置**：真正生效的是 `deploy_gitee_code`（§3.2）。
7. **`gitee-demo-init` 只传 host，不传 namespace**，但它依赖 `PROJECT_COMPANY`（all 组）；若把 `PROJECT_COMPANY` 改了，插件订阅目标租户也变。
8. **`gitee-sense` 模板硬编码 `.gitee.svc`**（`roles/gitee/gitee-sense/templates/sense-stack-values.yaml.j2:66,92`）→ ns 不是 `gitee` 时必错。
9. **cloudide 的 `KUBE_POD_NODE_TOLERATIONKEY: gitee-ide=true`**（`:162-163`）：若客户节点有其它 taint 而 IDE Pod 没容忍，会 Pending。
10. **`nodeport_enabled: false` 时 api-autotest 只有 ClusterIP**，报告只能 `kubectl logs` 里看（`api-autotest.yaml.j2:42-57`）。
11. **`gitee-one.yml` 的 post_tasks 会失败**：`finalize-navigation` 依赖 Redis sentinel 可连（`tasks/refresh-gateway-routes.yml:122-133,143-152`）。如果前面 one 刚起、redis 还没 ready，会 rescue 报错，但 **产品其实已部署成功** → agent 应该把它当"软失败"，继续后续产品并提示人工检查。
12. **`gitee-one.yml` 里有 db_type=dm 的硬失败**（`roles/gitee/gitee-one/tasks/main.yml:69-72`：gitee-one-logs 不支持达梦）。
13. **`host` 带协议/带端口会全线崩**（§4.3）。
14. **`sca`、`sense`、`certificate-management`、`gitee-all`、`gitee-apps`、`gitee-file-server`、`gitee-gid-demo-init` 这 7 个 playbook 不该由 agent 直接调**。

### 10.3 7.2.0 相对旧副本的差异

> 说明：旧副本 `/Users/barry/workspace/gitee/dsh-plugin/gitee-ansible` 无 `.git`、按 `.poc-chart-versions.json` 判定为 **7.1.2**。`deploy-config.yml` 两份**完全一致**（`diff` 无输出），所以下面的差异主要是 chart 版本与新增 role 任务。

| 类型 | 变化 | 证据 |
|---|---|---|
| chart 版本 | one 系列：database-init `7.1.0-release.1`→`7.2.0-release.7`；liquibase `7.1.0-release.1`→`7.2.0-release.29`；one `7.1.2-RELEASE-2`→`7.2.0-RELEASE-14`；one-mcp `6.2.0`→`7.1.2` | `group_vars/gitee-one/vars.yml:6,10,19,33` vs `.poc-chart-versions.json` |
| chart 版本 | 网关 `7.0.0`→`7.2.0-RELEASE-5`；access-gateway `0.1.39`→`0.1.77`；apps `4.40.0-20260403…`→`4.40.0-20261015…`；api-autotest `7.1.2-poc-release-33`→`7.2.0-poc-release-43`；scan `2.1.3`→`7.2.0`；team `…-1146-…`→`…-1170-…`；insight `-6`→`-9`；wiki `cad2944`→`a419570`；cloudide `2.8.59/2.8.56`→`2.8.511`；pipe `poc-20/poc-18`→`poc-22/poc-21`；gid 三个 chart 均升 | 各 `group_vars/gitee-*/vars.yml` |
| 新增任务 | `gitee-one` 新增 `finalize-navigation`/`refresh-gateway-routes`（清理 Redis 里过期的 insight 路由缓存 + 广播刷新），并在 `gitee-one.yml`、`gitee-all.yml` 加 `post_tasks` | `roles/gitee/gitee-one/tasks/{finalize-navigation.yml,refresh-gateway-routes.yml}`、`gitee-one.yml:20-27` |
| 新增目录 | `docker/kubernetes-{arm,x86}/kubectl`（两架构 kubectl 二进制） | `docker/**` |
| 新增文件 | `images/ops.list` | `images/ops.list` |
| 新增 role 目录 | `roles/gitee/gitee-gid/gitee-integrated-delivery/{defaults,files}`；`roles/license-server/files`；`roles/middlewares/seaweedfs-systemd/files`（后两个在旧副本里被 sparse/忽略排除，不确定是"新增"还是"旧副本没下"） | `diff -rq` |
| 删除文件 | `.poc-chart-versions.json`（7.1.x 的版本快照文件） | 旧副本根目录 |
| 删除目录 | 无（`roles/gitee/gitee-demo-init/files/datomate_1.0.30.zip` 仍在 git index；本副本因 sparse 排除 `*.zip` 未落盘） | `git ls-files` |
| 未变 | `deploy-config.yml` 357 行完全一致；`offline_package/*.sh`、`scripts/*`、`docs/*` 完全一致；playbook 文件集合一致（24 个）；中间件 role 集合一致 | `diff -r` 结果 |
| 文档 | `README.md` 自动化示例 `execProduct` 列表末尾新增 `ide`（旧副本无） | `README.md:606` |
| 结论 | **没有新增/删除应用**，没有新增 deploy-config 变量；7.2.0 = 底座/子产品 chart 大版本升级 + one 路由缓存收敛任务 + cloudide/ai 相关 chart 对齐 | — |

---

## 11. 命令手册（可直接复制）

> 约定：`⟨ns⟩`=命名空间（建议 `gitee`）、`⟨domain⟩`=业务域名或 IP（**不带协议/端口**）、`⟨ip⟩`=服务器 IP。
> 位置标注：**[宿主]**=目标服务器 shell；**[容器]**=ansible 容器内（bash 或 `sh` 均可，命令本身是 sh 兼容的）。

### 11.0 统一封装（可选，减少重复输入）

```bash
# [宿主] 定义快捷函数，后续都用它
NS=⟨ns⟩
DOMAIN=⟨domain⟩
ap() { nerdctl exec -w /data/gitee-ansible -i ansible_deploy /bin/sh -c "ansible-playbook $*"; }
```

### 11.1 前置（改配置）

```bash
# [宿主] 1) inventory：单机两行（用 # 注释，不要用 ;）
cat > /data/gitee-ansible/hosts.example <<'EOF'
[kubectl]
⟨ip⟩

[license_server]
⟨ip⟩

[swfs_server]
# 用 Minio 时留空
EOF

# [容器] 2) deploy-config 关键项（离线示例；在线把 runtime_registry 改回 docker-hub.gitee.work、chart_registry 改 osc-nexus）
sed -i 's@^runtime_registry:.*@runtime_registry: hub.gitee.local:5000@'                group_vars/all/deploy-config.yml
sed -i 's@^chart_registry:.*@chart_registry: local-chartmuseum@'                       group_vars/all/deploy-config.yml
sed -i 's@^GITEE_LICENSE_SERVER_HOST.*@GITEE_LICENSE_SERVER_HOST: ⟨ip⟩@'               group_vars/all/deploy-config.yml
sed -i 's@^  report_host:.*@  report_host: hub.gitee.local:5000@'                      group_vars/all/deploy-config.yml
sed -i 's@^https_enabled:.*@https_enabled: false@'                                     group_vars/all/deploy-config.yml
sed -i 's@^apps_create_tenant_db:.*@apps_create_tenant_db: false@'                     group_vars/all/deploy-config.yml   # 装 team
sed -i 's@^INIT_DEMO_DATA_ENABLE:.*@INIT_DEMO_DATA_ENABLE: true@'                      group_vars/all/deploy-config.yml   # 生产改 false
sed -i 's@^domain_port:.*@domain_port: 80@'                                            group_vars/all/deploy-config.yml
sed -i 's@^production:.*@production: false@'                                           group_vars/all/deploy-config.yml   # HA 改 true
```

### 11.2 离线制品（仅离线）

```bash
# [宿主]
cd /data
tar xvf gitee-ansible-playbook-⟨ver⟩.tar.gz
tar xvf gitee-ansible-artifacts-⟨ver⟩.tar.gz
nerdctl restart ansible_deploy

mkdir -p /data/chart_tmp && mv /data/chartmuseum/*.tgz /data/chart_tmp/ 2>/dev/null
chartmuseum_url=$(helm repo list | grep local-chartmuseum | awk '{print $2}')
for chart in /data/chart_tmp/*.tgz; do curl --data-binary "@$chart" ${chartmuseum_url}/api/charts; done
systemctl restart docker-registry.service
systemctl is-active docker-registry.service   # 期望 active
```

### 11.3 license

```bash
# [容器]
ap gitee-license.yml
# [宿主] 自检
systemctl is-active gitee-license && systemctl is-enabled gitee-license
```

### 11.4 命名空间 + 入口网关

```bash
# [容器]
ap gitee-ns.yml -e namespace=$NS -e host=$DOMAIN
ap gitee-access-gateway.yml -e namespace=$NS -e host=$DOMAIN
# [宿主] 校验
kubectl -n $NS get deploy gitee-access-gateway
kubectl -n $NS get svc gitee-access-gateway -o wide
```

### 11.5 中间件（可选，跳过也行）

```bash
# [容器]
ap middleware-container.yml -e namespace=$NS
# 仅用物理 SeaweedFS 时：
# ap middleware-systemd.yml -e namespace=$NS
# ap middleware-systemd-tools.yml -e namespace=$NS
```

### 11.6 底座 one（必须）

```bash
# [容器]
ap gitee-one.yml -e namespace=$NS -e host=$DOMAIN
# [宿主] 等到全部 Running（Job 为 Completed 正常）
kubectl -n $NS get pods | grep -Ev 'Running|Completed' ; kubectl -n $NS get job
```

### 11.7 demo 初始化（可选，必须在 one 全 Running 后）

```bash
# [容器]
ap gitee-demo-init.yml -e host=$DOMAIN
# 期望日志：plugin: datomate version ⟨x⟩ subscribe status is True
```

### 11.8 应用（按用户选择执行，顺序不要乱）

```bash
# [容器] code（POC 单机用 false；独占节点用 true）
ap gitee-code.yml -e namespace=$NS -e host=$DOMAIN -e gitee_code_local_path=false

# scan
ap gitee-scan.yml -e namespace=$NS -e host=$DOMAIN

# pipe 链（4 条，顺序固定）
ap gitee-jobcenter.yml -e namespace=$NS -e host=$DOMAIN
ap gitee-pipe.yml -e namespace=$NS -e host=$DOMAIN
ap gitee-opera.yml -e namespace=$NS -e host=$DOMAIN
ap gitee-jobcenter-tekton.yml -e namespace=tekton -e host=$DOMAIN -e minio_k8s_namespace=$NS

# wiki + office（成对）
ap gitee-wiki.yml -e namespace=$NS -e host=$DOMAIN
ap gitee-office.yml -e namespace=$NS -e host=$DOMAIN

# insight
ap gitee-insight.yml -e namespace=$NS -e host=$DOMAIN

# team（确认 apps_create_tenant_db=false）
ap gitee-team.yml -e namespace=$NS -e host=$DOMAIN

# repo（gid 之前）
ap gitee-repo.yml -e namespace=$NS -e host=$DOMAIN

# gid（需要 repo 已 ready；ai_install=true 会装 hermes）
ap gitee-gid.yml -e namespace=$NS -e host=$DOMAIN

# cloudide（域名 + x86；POC 用 false）
ap gitee-cloudide.yml -e namespace=$NS -e host=$DOMAIN -e gitee_cloudide_local_path=false

# 告警平台（POC 通常不装）
ap gitee-ops.yml -e namespace=$NS -e host=$DOMAIN
```

### 11.9 验证

```bash
# [宿主]
kubectl -n $NS get pods | grep -Ev 'Running|Completed'
helm list -n $NS
curl -sS -o /dev/null -w '%{http_code}\n' http://⟨domain⟩:⟨port⟩/
curl -sS -o /dev/null -w '%{http_code}\n' http://⟨domain⟩:⟨port⟩/apps/api/v1/tenant/ready/osc
```

### 11.10 清理异常 Pod / 重装单产品

```bash
# [宿主] 清异常 Pod
kubectl -n $NS get pod | egrep -v "(NAME|Running|Completed)" | awk '{print $1}' | xargs -r kubectl -n $NS delete pod

# [容器] 只更新配置/镜像，不删重装：先把 install 改 no
sed -i 's@^install:.*@install: no@' group_vars/all/deploy-config.yml
ap gitee-team.yml -e namespace=$NS -e host=$DOMAIN
# 改回
sed -i 's@^install:.*@install: yes@' group_vars/all/deploy-config.yml
```

### 11.11 自动化测试（可选，license 必须已激活）

```bash
# [容器]
ap gitee-api-autotest.yml -e namespace=$NS -e host=$DOMAIN \
   -e execProduct=one,code,team,pipe,scan,opera,insight,gid,repo,wiki,ide
# [宿主] 约 40 分钟；team 约 15 分钟；报告在 api-test Job 日志里
kubectl -n $NS get pods | grep api-test
kubectl -n $NS logs ⟨api-test pod⟩ --tail=200
```

### 11.12 一键脚本（**不推荐**，仅留档）

```bash
# [容器] /data/gitee-ansible
./deploy_onekey.sh --namespace gitee --domain ⟨domain⟩ --license_server ⟨ip⟩ \
  --registry_server ⟨registry-ip⟩ --deploy code,scan,pipe,wiki,team,insight,repo \
  --demo true --api_autotest true
```

---

## 12. `deploy_onekey.sh` 详细结论（第 6 题）

### 12.1 参数表（`deploy_onekey.sh:48-63` 声明，`:75-140` 解析）

| 参数 | 必填 | 缺省 | 实际作用 |
|---|---|---|---|
| `--namespace` | 否 | `gitee`（`:147-149`） | 命名空间 |
| `--deploy` | 文档写必填，实际可空 | 空 | 逗号分隔产品列表；空时走"lite 全量"分支（`:322-340`） |
| `--lite` | 否 | — | **声明为带值**（`:48-63` 统一加 `:`），但 case 里不 shift（`:90-93`）→ 会错位吞掉下一个参数 |
| `--domain` | 是（`:170-173` 检查） | — | `app_domain`，最终 `-e host=` |
| `--webide_domain` | 否 | — | 解析后**从未使用** |
| `--license_server` | 是（`:142-145`） | — | 写 `GITEE_LICENSE_SERVER_HOST`（`:260`） |
| `--registry_server` | 否 | — | 有值→`runtime_registry: <ip>:5000` + `chart_registry: local-chartmuseum`；无值→在线（`:177-191`） |
| `--gateway_update` | 否 | false | 已存在 gateway 时是否重装（`:273-292`） |
| `--deploy_gitee_fun` | 否 | 空 | **本意是喂 code 的功能开关，但没有任何示例/文档传它** → `deploy_gitee_proxima/scan/pipe/insight/code` 全被 sed 成 false（`:211-248`） |
| `--deploy_gid` | 否 | 空 | pipe 分支里 `gidDeploy`（`:361-377`） |
| `--demo` | 否 | false | `INIT_DEMO_DATA_ENABLE`（`:202-208`）+ 是否跑 demo-init（`:311-317`） |
| `--demo_type` | 否 | 1 | 解析后**从未使用**（`dataInit.demo_type` 不会被改） |
| `--api_autotest` | 否 | false | 结尾跑 apitest（`:427-437`） |
| `--production` | 否 | false | `production` + lite 分支里决定 `gitee_code_local_path`（`:252-257,379`） |

### 12.2 内部逻辑（按执行顺序）

1. `set -eo pipefail`（`:4`）；`master_ip` 从 `hosts.example` 的 `[kubectl]` 取（`:45`）。
2. 打印摘要（`:152-164`）→ `nerdctl restart ansible_deploy`（`:167`）。
3. 改 deploy-config：registry/chart_registry（`:177-191`）、`lite_enabled`（`:194-200`）、`INIT_DEMO_DATA_ENABLE`（`:202-208`）、code 功能开关（`:211-248`）、`production`（`:251-257`）、`GITEE_LICENSE_SERVER_HOST`（`:260`）、`tekton_host=master_ip`（`:263`）。
4. `gitee-license.yml`（`:269`）。
5. ns 不存在才 `gitee-ns.yml`（`:272`）→ `deploy_gateway`（`:273-294`，已存在且 `gateway_update!=true` 则跳过）。
6. one：`helm ls | grep gitee-one` 判断是否已装；未装则 `gitee-one.yml` + `kubectl get pods | grep gitee-one` 粗校验（`:297-310`）；demo 开启则 `sleep 120` 后 `gitee-demo-init.yml`（`:311-317`）。
7. 子产品循环（`:321-384`）：lite 分支固定顺序 team→code→jobcenter→pipe→opera→tekton→wiki→cloudide（`:326-340`）；非 lite 按 `--deploy` 顺序，`pipe` 特判展开成 4 条（`:359-377`），其它 `gitee-${app}.yml`（`:381`）。
8. `api_test()`（`:427-437`）：先 `check_podstatus()`，再两次 `read -p` 人工确认，最后跑 apitest。

### 12.3 实锤 bug 清单

| # | 问题 | 行号 | 后果 |
|---|---|---|---|
| 1 | `--deploy_gitee_fun` 无人传值 → 所有 `deploy_gitee_*` 被写成 false | `:211-248` | code 部署后没有 proxima/pipe/scan/insight 功能开关，UI 入口消失/接口 404 |
| 2 | `check_podstatus()` 用未定义 `$i`、`$2`，且 `while` 里递归调用自己 | `:393-397,411` | `set -u` 未开时不会崩，但 `sed -n 'p'` 无效 → 取不到 pod 名 → 检查形同空转；`api_autotest=true` 时可能死循环 2880×10s |
| 3 | `--lite` 在 getopt 里是带值参数，case 不 shift | `:66-71,90-93` | `--lite true` 会把 `true` 当成下一个参数，`--deploy` 解析错位 |
| 4 | L330 `-e namespace=$ns` 用未定义 `$ns` | `:330` | lite+production 分支 code 部署到空 ns → 失败 |
| 5 | `--webide_domain`、`--demo_type` 解析后未使用 | `:98-101,126-129` | cloudide/demo 类型无法通过脚本设置 |
| 6 | `set -e` + `helm ls | grep` 判空 | `:298` | `if cmd` 位置安全，但 `:304-310` 的 `kubectl get pods | grep` 依赖 `$?` 已是上一条命令的，判断对象含糊 |
| 7 | one 已存在就**跳过 demo** | `:298-318` | 重跑脚本时 demo 永远不会补做 |

### 12.4 是否推荐 agent 使用

**不推荐。** 理由：① 上表 7 个 bug；② 它内部 sed 改的是同一份 `deploy-config.yml`，会覆盖 agent 已精心设置的值（尤其 `deploy_gitee_*`）；③ 它没有幂等语义（one 已存在就跳过，导致 demo/初始化漏做）；④ 它把"产品清单→开关"的映射做错了。

补充证据：**`deploy_onekey.sh` 与 gdeploy/ansible.cfg 在 7.1.2 与 7.2.0 两份副本中逐字节一致**（`diff -q` 无差异），说明 7.2.0 **没有为它做任何适配**——而 7.2.0 新增的 `finalize-navigation`、`gitee-gid` 的 hermes 分支、cloudide 的 `KUBE_POD_NODE_TOLERATIONKEY` 等都不在它的执行路径里。
**推荐 agent 走"逐 playbook + 显式 `-e`"路线**（§11），只把 `deploy_onekey.sh` 当成"顺序参考"。

---

## 13. 未确认项

1. **artifacts 离线包的内部目录结构**（`.tgz` 是否直接落在 `/data/chartmuseum/`、镜像 tar 是否落在 `/data/docker-registry/`）——仓库内无说明，需要拿到真实包 `tar tf` 确认。
2. **`GIEE_CODE_SSH_PORT` 改了之后网关模板的 30004 是否需要同步改**：`gitee-access-gateway.yaml.j2:48-50` 是硬编码 30004，与 `deploy-config.yml:198` 的变量无引用关系；两者不一致时以哪个为准未确认。
3. **`docker-registry.service` 的实际单元文件**：gitee-ansible 的 `roles/docker-registry/` 是 `docker run` 方式（`roles/docker-registry/tasks/main.yml:17-26`），而 README 让 `systemctl restart docker-registry.service`——以 one-ansible 装的 systemd 单元为准（one-ansible 侧确认，gitee-ansible 侧不适用）。
4. **`gitee-demo-init` 的 zip 清单**：本副本被 sparse 排除，真实包含 `datomate_1.0.30.zip`；是否还有其它 zip 未确认。
5. **接口路径清单**：仓库内只有 `/apps/api/v1/*` 系列（`roles/gitee/gitee-demo-init/defaults/main.yml:7-11`）和网关 `/api/admin/routes`（`gitee-gid-hermes/tasks/main.yaml:55`）。各产品的业务 API 前缀（如 one 的 `/one-api`、code 的 `/api/v3`）**在仓库里没有**，需另找产品接口文档。
6. **`gitee-sense` 的产品定位与是否需要独立中间件 ns**：`gitee-sense.yml` 多 prompt 一个 `middleware_namespace`，但模板未使用该变量（grep 无引用）→ 该 prompt 可能是历史残留，未确认。
7. **`sca` 的安装变量 `sca_install`**：仓库内无定义，推测由外部 `-e` 传入；未在 README/文档中找到说明。
8. **`install_dir: ~/gitee-deploy` 与 `/data/gitee-ansible` 的关系**：values 文件落地在 `~/gitee-deploy/<release>/`，与代码目录分离；`offline-installed.yml` 用的 `{{ install_dir }}/ansible/plugins/` 是否真实存在未确认（默认值下不存在）。
9. **`hostAliasesIp/hostAliasesHostnames`（`deploy-config.yml:280-282`）默认 `127.0.0.1/foo.local`** 是否会在非自定义域名场景污染 tekton 配置——未验证。
10. **`gitee-one.yml` 的 `finalize-navigation` 在 Redis 未就绪时是否会失败**：代码有 rescue（`finalize-navigation.yml:167-175`），但 `refresh-gateway-routes.yml:179-185` 的失败是否会让整个 playbook `failed` 取决于 Ansible 行为，建议现场观察一次。
