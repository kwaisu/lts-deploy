# one-ansible 可执行分析手册

> 分析对象：`/Users/barry/workspace/gitee/dsh-plugin/lts-deploy/_analysis/one-ansible`（git 分支 `release-poc-7.2.0`，sparse checkout，`*.tar.gz` / `*.tgz` / `*.rpm` 等二进制未下载）
>
> 用途：供编写 DSH agent skill（客户环境部署 preset）使用。所有结论以 **setup.sh 与 role 代码为准**，README 与之冲突处在文中显式标注"**以脚本为准**"。
>
> 标注约定：`文件:行号`；「✅ 可用」「❌ 不可用」「⚠️ 解析但无效」；「未确认」= 仓库内无证据，需现场实测。

---

## 1. 概览

one-ansible 是一个**单入口 shell 脚本 + Ansible 容器**的部署工具，在**首台 master 节点**上以 root 执行 `setup.sh`，由它完成：

| 层级 | 交付物 | 实现位置 |
|---|---|---|
| 宿主机运行时 | containerd 1.7.6 + nerdctl（tar 方式安装） | `setup.sh:502-551`（install_containerd） |
| 离线 yum/apt 源 | nginx 容器 + `offline` repo（端口 6789，basic auth） | `roles/offline-repo` |
| 镜像仓库 | docker-registry 二进制 + nginx 反代（端口 5000，basic auth） | `roles/docker-registry` |
| K8s 集群 | kubeadm 1.26.15 + calico + coredns + metrics-server + krew | `runtime-k8s-v1.26.yml`、`roles/k8s-v1.26` |
| 存储 | NFS server + StorageClass `managed-nfs-storage`；local-path StorageClass | `storage-nfs.yml`、`storage-local.yml` |
| Helm chart 仓库 | 离线：chartmuseum（NodePort 32080）；在线：nexus `osc-nexus` | `roles/helm-chartmuseum` |
| istio | istio 1.19.8（istioctl 安装） | `roles/istio`（**默认不装**，见 §4.1） |
| 监控 | victoria-metrics-k8s-stack + grafana（NodePort 30091） | `app-k8s-monitor.yml`、`roles/monitor` |
| 日志 | clickhouse/clickvisual/kafka/fluent-bit（需物理 DB） | `app-k8s-journal.yml`、`roles/journal` |
| 物理 MySQL/PG | 仓库内**未见**独立 role（`group_vars/middleware/*` 仅有 dkron/journal/node_exporter） | 未确认 |

**执行模型**：`setup.sh`（宿主机 shell）负责"把容器和离线资源准备好"，所有 Ansible 操作都通过 `nerdctl exec ... ansible_deploy /bin/sh -c "ansible-playbook xxx.yml"` 在容器内执行（例如 `setup.sh:488`、`setup.sh:619`、`setup.sh:675`）。

**入口（main 的三个分支）**：
- `bash setup.sh <参数>`：完整部署（默认分支，`setup.sh:925-946`）
- `bash setup.sh download_files`：只下载 `files` 资源包（`setup.sh:909-911`）
- `bash setup.sh setup_k8s_addons <参数>`：已有 K8s 集群时，只补装 ansible 容器/helm/istio（`setup.sh:912-924`）

---

## 2. 前置条件

证据与要求：

| 项 | 要求 | 证据 |
|---|---|---|
| 用户 | **必须 root** | `README.md:12`；`ansible.cfg:3`（`remote_user = root`）；`ssh-access.yml:51-54`（向 root 推公钥） |
| 执行位置 | **只在首台 master 上执行**（该节点需能免密 SSH 到其它节点） | `README.md:31`、`README.md:35` |
| 主机名 | 集群内**所有节点主机名必须唯一** | `README.md:11`；检查逻辑 `roles/pre-install-check/tasks/check-hostname.yml`（⚠️ 但 `pre-install-check.yml` **未被 setup.sh 调用**，需手动跑） |
| 内核 | ≥ 4.0.0 | `README.md:13`；另有升级脚本 `tools/scripts/kernel_upgrade.sh` |
| 系统 | 干净系统，不要预装 docker/containerd | `README.md:14` |
| OS 白名单（脚本硬编码） | CentOS / RedHat7 / RedHat8 / Rocky / openEuler(含 OpenEuler) / kylin / Ubuntu / SuSE / uos20 | `setup.sh:232-273`（get_arch） |
| 架构 | x86_64→`x86`，aarch64→`arm64`，其它直接退出 | `setup.sh:276-290` |
| 磁盘 | `/data` 需承载 containerd/registry/etcd/kubelet/nfs/chartmuseum 数据；参考配额 `cpu:4 / mem:8G / /:100G / /data:500G` | `group_vars/all.yml:2,119-141`；`roles/pre-install-check/vars/main.yml:1-13` |
| 端口 | 6443(K8s API)、5000(registry)、6789(离线源)、38080(chartmuseum 容器内)、32080(chartmuseum NodePort)、30091(grafana)、8080/其它 NodePort | `group_vars/all.yml:45,51,57,164`；`roles/monitor/templates/grafana-values.yaml.j2:18` |
| 宿主机工具 | `getopt`(util-linux)、`curl`、`tar`、`envsubst`(gettext)、`kubectl`、`nerdctl`、`cfssl`（ca-cert/registry 用）、`openssl` | `setup.sh:91`、`setup.sh:307`、`setup.sh:528-529`、`roles/offline-repo/tasks/nginx.yml:60` |
| 网络 | 节点互通；在线模式需外网（见 §7） | `README.md:30` |

---

## 3. 目录与关键文件

顶层（`ls`）与用途：

| 文件 | 作用 | 关键行 |
|---|---|---|
| `setup.sh` | 唯一入口，951 行 | 见 §4 |
| `README.md` | 客户文档（含扩展操作命令） | — |
| `ansible.cfg` | inventory=`./hosts.example`，私钥 `/root/.ssh/id_rsa_osc_ansible`，日志 `./log/ansible.log` | `ansible.cfg:2-7` |
| `hosts.example` | **inventory（运行时生成/覆盖）** | §4.3 |
| `hosts_auto.example` | inventory 模板（`__XXX__` 占位符） | `hosts_auto.example:1-57` |
| `hosts` | 旧静态 inventory（setup.sh 不使用） | — |
| `hosts-baiducloud.example` | 百度云环境样例（setup.sh 不使用） | — |
| `group_vars/all.yml` | **全局变量主文件（191 行）**，setup.sh 会 sed 改写其中 5 个变量 | §8.1 |
| `group_vars/runtime-k8s/all-architecture.yml` | 镜像/Chart 版本清单（346 行） | `:2,4,230-238,277+` |
| `group_vars/middleware/{journal,dkron,node_exporter}/vars.yml` | 中间件参数 | — |
| `group_vars/cluster.yml` | `insecure_registries` | `:2` |
| `offline-installed.yml` | 离线 yum 源安装 playbook（探测源目录 + nginx） | `:1-22` |
| `package.yml` | **离线打包**（拉 chart/镜像清单，非部署） | `:6-7` |
| `gdeploy` | 容器执行助手，安装到 `/usr/local/bin/gdeploy` | `setup.sh:469`；`gdeploy:1-78` |
| `log/ansible.log` | 宿主机 + 容器共用日志（`log/` 必须存在） | `setup.sh:36,40`；`ansible.cfg:7` |
| `tools/scripts/*.sh` | 运维工具（内核升级、LVM、挂载、推镜像等），**setup.sh 不调用** | `tools/scripts/` |
| `客户现场前准备.md` | 打包离线 registry 的方式（tar `/data/docker-registry`） | `:50-55` |

Playbook 一览（按用途）：

| Playbook | 用途 | 被谁调用 |
|---|---|---|
| `configure-python.yml` | 探测 kubectl 节点 python 解释器并写入 `group_vars/all.yml` 的 `ansible_python_interpreter` | `setup.sh:488` |
| `ssh-access.yml` | 生成密钥 + 推公钥 + ping | `setup.sh:588` |
| `offline-installed.yml` | 装离线 yum 源（nginx） | `setup.sh:619` |
| `runtime-ca-cert.yml` | 生成/分发 CA | `setup.sh:638` |
| `chrony.yml` | 时间同步（内含 offline-repo + ca-cert） | `setup.sh:796` |
| `runtime-k8s-v1.26.yml` / `-ha.yml` | K8s 集群 | `setup.sh:675,681` |
| `runtime-nfs-client.yml` | 各节点 nfs-utils | `setup.sh:702` |
| `storage-nfs.yml` | NFS server + StorageClass `managed-nfs-storage` | `setup.sh:773` |
| `storage-local.yml` | local-path StorageClass | `setup.sh:843` |
| `runtime-helm.yml` | chart 仓库（chartmuseum/nexus） | `setup.sh:750` |
| `runtime-istio.yml` | istio | `setup.sh:727`（默认跳过） |
| `app-k8s-monitor.yml` | 监控 | `setup.sh:820` |
| `app-k8s-journal.yml` | 日志 | `setup.sh:866`（默认跳过） |
| `app-k8s-ansible.yml` | **集群内** ansible-deploy Deployment | **无人调用**（`setup.sh:889` 所在函数是死代码） |
| `runtime-k8s-add-node.yml` | 扩容加节点 | 手动（`README.md:375`） |
| `storage-nas.yml` / `node-exporter.yml` / `dkron-backup.yml` / `runtime-nginx-ha.yml` / `app-k8s-efk.yml` / `app-k8s-dashboard.yml` / `runtime-cloudbeaver.yml` | 可选扩展 | 手动，见 README 第二章 |

Roles 关键清单（`roles/`，共 31 个）：

```
ansible            集群内 ansible-deploy Deployment
ca-cert            CA 生成与分发（/opt/.certs）
chrony             时间同步
containerd         containerd 1.7.6 + buildkit
docker-registry    registry 二进制 + nginx 反代（5000）
docker-config      daemon.json（已注释不用）
helm               helm 3.14.2 二进制
helm-chartmuseum   离线 chartmuseum（NodePort 32080）/ 在线 nexus
istio              istioctl 1.19.8
journal            clickhouse/clickvisual/kafka/fluent-bit
k8s-v1.26          kubeadm 集群（common/node/main-master/other-master）
k8s-v1.26-add-node 扩容
krew               kubectl 插件
local-storage      local-path-provisioner + StorageClass local-path
lvscare            HA VIP（kubeasz lvscare）
monitor            victoria-metrics + grafana + node-exporter
nas / nfs          NAS / NFS server+client+StorageClass
nginx-ha           nginx + keepalived（HA，手动）
offline-repo       离线 yum/apt 源（nginx 容器 + 多系统源目录）
pre-install-check  主机名/资源检查（未被 setup.sh 调用）
common             helm-install / push-images / copy-registry（copy-registry 整体注释）
dkron / efk / etcd-cluster / kernel-parameters / cloudbeaver / docker-registry_container
```

---

## 4. setup.sh 解析

### 4.1 参数表（含真实可用性）

默认值来自 `setup.sh:17-29`，解析在 `parse_and_validate_args()`（`setup.sh:89-224`），getopt 长选项白名单在 `setup.sh:91`。

| 参数 | 变量 | 默认值 | 实际行为 | 可用性 |
|---|---|---|---|---|
| `-p, --password` | `ssh_pass` | `<default-ssh-password>`（`setup.sh:17`） | 传给容器 `-e ssh_password`、传给 `ssh-access.yml -e ansible_ssh_pass`；**只有显式传空串**才触发"不能为空"退出（`setup.sh:166-170`） | ✅ |
| `--type` | `install_type` | `offline`（`:18`） | 只判断 `== "online"`（`:146`、`:328`）；**任何非 online 值都按 offline 走**，无枚举校验 | ✅（但无校验） |
| `--ha` | `install_ha` | `false`（`:19`） | 选 `runtime-k8s-v1.26-ha.yml` 并 sed `k8s_install_ha`（`:670-682`） | ✅ |
| `--chrony` | `install_chrony` | `true`（`:20`） | 布尔校验（`:157-163`） | ✅ |
| `--nfs` | `install_nfs` | `true`（`:21`） | 同上 | ✅ |
| `--install_nfs_client` | `install_nfs_client` | `true`（`:22`） | case 分支存在于 `:117`，但 **getopt 白名单（`:91`）没有它** → getopt 报错 → 打印 usage 并 `exit 0` | ❌ |
| `--install_istio` | `install_istio` | **`false`**（`:23`） | 同上：case 在 `:118`，getopt 白名单缺失 → **无法通过命令行开启 istio** | ❌ |
| `--install_helm` | `install_helm` | `true`（`:24`） | 同上：case 在 `:119`，getopt 缺失 → 不能关闭 helm | ❌ |
| `--monitor` | `install_monitor` | `true`（`:25`） | ✅ | ✅ |
| `--localstorage` | `install_local_storage` | `true`（`:26`） | ✅ | ✅ |
| `--journal` | `install_journal` | `false`（`:27`） | ✅（但需先有物理 MySQL，见 `group_vars/middleware/journal/vars.yml`） | ✅ |
| `--apm` | `install_apm` | `false`（`:28`） | 解析、打印、写日志，**从未被任何逻辑使用**（无 apm role） | ⚠️ 无效 |
| `--gitee` | `install_gitee` | `true`（`:29`） | 同上，**setup.sh 不部署 gitee / gitee-ansible** | ⚠️ 无效 |
| `--basicapp` | — | — | getopt 声明了 `basicapp:`（`:91`），但 case 无此分支 → 落到 `*) usage`（`:129`）→ **打印帮助后 exit 0，什么都不装** | ❌ |
| `--registry-url` | `registry_url` | online: `docker-hub.gitee.work`；offline: `hub.gitee.local:5000`（`:146-154`） | online 写入 `runtime_registry`（`:340`）；**offline 模式下会被 `:366` 强行改写为 `hub.gitee.local:5000`，等于无效** | ✅(online) / ⚠️(offline) |
| `--chart-url` | `chart_url` | online: `https://osc.gitee.work/repo/api/helm/gitee-helm-prod`；offline: `http://<master-ip>:38080`（`:149,153`） | 写入 `chart_registry_url`（`:338,353`） | ✅ |
| `--master-ip` | `__MASTERS_IPS__` | **必填**，为空则报错并 usage（`:134-137`） | 逗号分隔 → 换行（`:101`） | ✅ |
| `--node-ip` | `__NODE_IPS__` | 空 | 写 `[nodes]` | ✅ |
| `--kubectl-ip` | `__KUBECTL_IP__` | 默认 = master（`:140`） | 写 `[kubectl]` | ✅ |
| `--nfs-ip` | `__NFS_SERVER_IP__` | 默认 = master（`:141`） | 写 `[nfs_server]` | ✅ |
| `--repo-ip` | `__OFFLINE_REPO_IP__` | 默认 = master（`:142`） | 写 `[offline_repo]` | ✅ |
| `--registry-ip` | `__REGISTRY_IP__` | 默认 = master（`:143`） | 写 `[registry]`；offline 模式据此 sed `runtime_registry_server: <ip>:5000`（`:355-365`） | ✅ |
| `--other-master-ip` | `__OTHER_MASTER_IPS__` | 空 | 写 `[other_master]` | ✅ |
| `--add-node-ip` | `__NEW_NODE_IPS__` | 空 | **只写 `[new_nodes]`，不会触发扩容 playbook** | ⚠️ 仅写 inventory |
| `-h, --help` | — | — | usage + `exit 0`（`:85`） | ✅ |

布尔参数会被格式校验：`install_ha install_chrony install_nfs install_nfs_client install_istio install_helm install_monitor install_local_storage install_journal install_apm install_gitee` 只接受 `true|false`，否则 `exit 1`（`setup.sh:156-163`）。

> **重要差异（以脚本为准）**
> 1. `usage()` 写 `--install_istio 是否安装 istio（默认: true）`（`setup.sh:67`），但实际默认是 `false`（`setup.sh:23`），且该参数根本不被 getopt 接受。
> 2. README 说"默认将会部署 … istio …"（`README.md:78`）——**不成立**：默认不装 istio。
> 3. README 的 `-h` 输出片段（`README.md:84-107`）与 `setup.sh:56-86` 不一致：README 缺 `--install_nfs_client/--install_istio/--install_helm/--registry-url/--chart-url`，多了不存在的说明（如 `--basicapp`）。
> 4. README 声称 `--gitee` 控制 Gitee 安装（`README.md:97`），脚本里是空转。

### 4.2 执行阶段（函数级顺序）

`main()`（`setup.sh:907-948`）——**默认分支**（无子命令时）：

| # | 函数 | 行号 | 动作 | 跳过/失败条件 |
|---|---|---|---|---|
| 1 | `parse_and_validate_args` | 89-224 | 解析参数、生成 `hosts.example`、打印配置 | `--master-ip` 为空 → usage；布尔非法 → exit 1 |
| 2 | `chang_path` | 293-295 | sed 替换 `roles/common/tasks/copy-registry.yml` 里的 `PWD` | 该文件整体被注释，实际无副作用 |
| 3 | `get_arch` | 227-291 | 探测 `OS` / `ARCH` | 非 linux-gnu、未知发行版、未知架构 → exit 1（`:266,272,289`） |
| 4 | `prepare_install` | 323-371 | **online**：下载 files 包 + 改 4 个变量；**offline**：校验 `./files` + 改 4 个变量 | offline 时 `./files` 缺失或为空 → `exit 1`（`:344-347`） |
| 5 | `ensure_containerd` | 373-400 | 检查 `nerdctl` 与 containerd 服务 | 缺失/未运行 → 调 `install_containerd` |
| 6 | `load_ansible_image` | 553-581 | `cat files/ansible/<arch>/image.tar.gz* > files/ansible_images.tgz`；`nerdctl load`；把 7 类离线资源 `cp` 进 `roles/*/files` | 任一路径缺失即 `cat/cp` 报错（无友好提示） |
| 7 | `ensure_ansible` | 403-433 | 容器存在且在运行 → `nerdctl restart ansible_deploy`；不存在/已停止 → 删除并 `run_ansible` | 失败 exit 1 |
| 8 | `copy_ssh_key` | 583-601 | 容器内 `ansible-playbook ssh-access.yml -e ansible_ssh_pass=<pass>` | 失败 exit 1 |
| 9 | `config_modification` | 485-500 | 容器内 `ansible-playbook configure-python.yml`（写 `ansible_python_interpreter`） | 失败 exit 1 |
| 10 | `copy_cert` | 633-650 | 容器内 `runtime-ca-cert.yml` | 失败 exit 1 |
| 11 | `run_offline_repo` | 603-631 | 宿主 `detect-repo-dir.sh` → 拼 `yum-repo.tgz` → sed `offline_repo_base_dir` → 容器内 `offline-installed.yml`（装 nginx 离线源） | 探测为空 → exit 1（`:610`） |
| 12 | `run_chrony` | 791-812 | 容器内 `chrony.yml`（内部会再跑一遍 offline-repo + ca-cert） | `install_chrony=false` → 跳过 |
| 13 | `ensure_kubernetes` | 653-665 | `kubectl get nodes --no-headers \| grep -q ' Ready '`；不 Ready 才 `install_kubernetes` | 已有 Ready 节点 → 跳过（`：657`） |
| 14 | `install_kubernetes` | 668-695 | `--ha true` → `runtime-k8s-v1.26-ha.yml`；否则 `runtime-k8s-v1.26.yml`；并 sed `k8s_install_ha` | 失败 exit 1 |
| 15 | `run_nfs_client` | 697-719 | 容器内 `runtime-nfs-client.yml` | `install_nfs_client=false` 跳过（CLI 无法设置） |
| 16 | `run_nfs` | 768-789 | 容器内 `storage-nfs.yml`（NFS server + SC） | `--nfs false` 跳过 |
| 17 | `run_storage_local` | 838-859 | 容器内 `storage-local.yml` | `--localstorage false` 跳过 |
| 18 | `run_helm` | 745-766 | 容器内 `runtime-helm.yml`（chart 仓库） | `install_helm=false` 跳过（CLI 无法设置） |
| 19 | `run_istio` | 722-743 | 容器内 `runtime-istio.yml` | **默认跳过**（`install_istio=false`） |
| 20 | `run_monitor` | 815-836 | 容器内 `app-k8s-monitor.yml` | `--monitor false` 跳过 |
| 21 | `run_journal` | 861-882 | 容器内 `app-k8s-journal.yml` | `--journal` 为 false（默认）跳过 |

其它分支：

- `setup.sh download_files`（`setup.sh:909-911`）：仅调 `download_files`，参数解析被完全跳过 → 若要自定义 `files_package_url` 只能改脚本。
- `setup.sh setup_k8s_addons <参数>`（`setup.sh:912-924`）：`parse → chang_path → get_arch → prepare_install → load_ansible_image → ensure_ansible → copy_ssh_key → config_modification → run_helm → run_istio`。**不做 containerd 安装、不做 K8s 安装**（前提：已有 K8s + 已有 nerdctl）。首个参数 `setup_k8s_addons` 会被 getopt 当作非选项参数推到末尾，不影响解析。

### 4.3 hosts 文件处理（关键机制）

1. **模板**：`hosts_auto.example`（占位符 `__MASTERS_IPS__` / `__NODE_IPS__` / `__KUBECTL_IP__` / `__NFS_SERVER_IP__` / `__OFFLINE_REPO_IP__` / `__REGISTRY_IP__` / `__OTHER_MASTER_IPS__` / `__NEW_NODE_IPS__`）。
2. **每次执行都会覆盖**：`cp hosts_auto.example hosts.example`（`setup.sh:202-208`，`INVENTORY_FILE=hosts_auto.example`、`INVENTORY_MODIFYFILE=hosts.example`）。
3. **替换**：对 `replacements` 关联数组逐项 `awk gsub`（`setup.sh:211-215`）→ 把一个占位符替换成多行 IP（逗号已被 `tr ',' '\n'` 转换，`:101-111`）。
4. **清理残留**：仍含 `__xxx__` 的行会被整行注释掉（`setup.sh:218-220`）→ 于是 `[other_master]`、`[new_nodes]` 等为空分组保留，不会语法报错。
5. **密码不入 inventory**：`ssh_pass` 只在两个地方出现——容器环境变量 `ssh_password`（`setup.sh:451`）和 `ssh-access.yml -e ansible_ssh_pass=...`（`setup.sh:588`）。`hosts.example` 内**不含** `ansible_password`。
6. **免密的建立方式**：容器内跑 `ssh-access.yml`：
   - `ssh_key_path = $HOME/.ssh/id_rsa_osc_ansible`（`ssh-access.yml:4`），不存在则 `ssh-keygen -t rsa -N "" -C deploy@oschina.cn`（`:29-31`）；
   - `ssh-keyscan` 目标 = `groups['all'] - localhost`（`:6,33-42`），并清空这些主机的旧 known_hosts 记录（`:17-22`）；
   - 第二 play 目标排除 `localhost` 与 `groups['vip']`（`:44`），用 `authorized_key` 把公钥写入远端 root（`:50-54`）。
   - 由于容器把宿主 `/root/.ssh` 挂载到 `/root/.ssh`（`setup.sh:454`），**密钥最终落在宿主 `/root/.ssh/id_rsa_osc_ansible`**，与 `ansible.cfg:6` 的 `private_key_file` 一致。
7. **后果（重要）**：手工编辑 `hosts.example`（如填 `[nfs_server]`、`[new_nodes]`、`[node_exporter]`、`[nginx_ha]`）会被下一次 `setup.sh` 覆盖。扩容/扩展场景应**直接改 `hosts.example` 后手动跑 playbook**，不要再跑 `setup.sh`。

### 4.4 online 与 offline 的差异（逐项）

| 动作 | online | offline | 证据 |
|---|---|---|---|
| `./files` 准备 | `curl -C - -o files.tgz "$files_package_url"` → `tar xf` → `rm -rf files/.git` | **不下载**，要求 `./files` 已存在且非空 | `setup.sh:307-313` vs `:344-347` |
| `install_type` | sed 成 `online` | sed 成 `offline` | `:334` / `:350` |
| `chart_registry` | `osc-nexus`（在线 nexus） | `local-chartmuseum`（本地 chartmuseum） | `:337` / `:352` |
| `chart_registry_url` | `--chart-url` 或 `https://osc.gitee.work/repo/api/helm/gitee-helm-prod` | `--chart-url` 或 `http://<master-ip>:38080` | `:338` / `:353`，默认值 `:149,153` |
| `runtime_registry` | `--registry-url` 或 `docker-hub.gitee.work` | **强制** `hub.gitee.local:5000` | `:340` / `:366` |
| `runtime_registry_server` | 不改 | sed 为 `<[registry] 的第一个 IP>:5000` | `:355-365` |
| K8s 镜像来源 | 从 `docker-hub.gitee.work/gitee-prod/*` 拉取 | 从本机 registry `/data/docker-registry` 提供（同 `hub.gitee.local:5000` 域名） | `all-architecture.yml:4,277+`；`runtime-k8s-v1.26.yml:37-53` |
| 镜像导入 | `nerdctl load` 只导 ansible 镜像；其余在线拉 | 同（**registry 内容必须预先存在于 `/data/docker-registry`**，见 §6） | `setup.sh:559-560`；`roles/common/tasks/copy-registry.yml`（整体注释） |
| 离线 yum 源 | **仍然安装**（`run_offline_repo` 无 install_type 判断） | 安装 | `setup.sh:936` |
| 外网依赖 | 需要：files 包 URL、`docker-hub.gitee.work`、`osc.gitee.work` | 无（全部本地） | §7 |

> `runtime-k8s-v1.26.yml` 内部还有一处 `install_type` 判断：只有 `offline` 才在 `[registry]` 节点部署 docker-registry 并处理镜像（`:37-53`）。因此 **online 模式不会在本机搭私有 registry**，所有节点直接拉 `docker-hub.gitee.work`。

### 4.5 global_data_dir 的作用与默认值

- 默认 **`/data`**，定义在 `group_vars/all.yml:2`。
- `setup.sh:46` 用 `awk -F': ' '/global_data_dir:/ {print $2}' group_vars/all.yml` 把它读成 shell 变量，随后派生（`setup.sh:47-52`）：
  - `gitee_ansible_dir = $global_data_dir/gitee-ansible`（挂进容器 `/data/gitee-ansible`）
  - `containerd_data = $global_data_dir/containerd`
  - `nerdctl_data = $global_data_dir/nerdctl`
  - `registry_data_dir = $global_data_dir/docker-registry`
- Ansible 侧所有数据目录都挂在它下面：`docker.data_dir`、`docker.registry_data_dir`、`containerd.data_dir`、`kubelet.data_dir`、`etcd.data_dir`、`nfs.server.share_directory`、`local_path`、`chartmuseum_data_dir`（`group_vars/all.yml:53,74,119-141`）。
- **为什么仓库要放 `/data`**：
  1. `run_ansible` 把 `$path`（=脚本所在目录=pwd）挂载为容器内 `/data/one-ansible`（`setup.sh:455`），而所有 `nerdctl exec -w /data/one-ansible` 的路径是**硬编码**的（`:488,619,675,681,702,727,750,773,796,820,843,866`）。仓库放在 `/data/one-ansible` 时，宿主路径与容器路径天然对齐，README/运维手册里所有命令都可直接复制。
  2. 离线包解压到 `/data` 后正好得到 `/data/one-ansible`（README:50,55），与 `global_data_dir` 派生路径一致。
  3. `/data` 通常是大盘挂载点（`pre-install-check/vars/main.yml:7` 要求 200–500G），containerd/registry/etcd 数据才不会写满 `/`。
- 若改 `global_data_dir`：需同时保证仓库实际位于 `<global_data_dir>/one-ansible`，否则容器里 `/data/one-ansible` 会指向别处（脚本不会报错，但后续手工命令按 README 的 `/data/one-ansible` 就会打空）。

### 4.6 root / 免密 / ssh_key 的要求汇总

| 问题 | 答案 | 证据 |
|---|---|---|
| 是否要求 root？ | 是。部署机与所有被部署节点都用 root（`remote_user=root`，推 root 公钥） | `README.md:12`、`ansible.cfg:3`、`ssh-access.yml:51` |
| 被部署节点是否要免密？ | **不要求预先免密**，但要求 root 密码可用（`-p`），由 `ssh-access.yml` 建立免密；建立后所有 playbook 走密钥 | `setup.sh:588`、`ssh-access.yml:29-54` |
| ssh_key 如何处理？ | 自动生成 `~/.ssh/id_rsa_osc_ansible`（rsa、无口令），写入每个节点 root 的 authorized_keys；宿主 `/root/.ssh` 与容器共享 | `ssh-access.yml:4,30`、`setup.sh:454`、`ansible.cfg:6` |
| 密码会落盘吗？ | 会：`log/ansible.log` 记录了含 `-e ansible_ssh_pass='<明文>'` 的命令（`setup.sh:591`，注意 `:590` 只对屏幕做了 `***` 掩码） | `setup.sh:589-591` |

### 4.7 失败可重入性

`setup.sh` 全部失败路径都是直接 `exit 1`（`set -o errexit` + 各函数显式判断）。**可以直接重跑**，逐阶段幂等性：

| 阶段 | 重跑行为 | 幂等性 |
|---|---|---|
| `download_files` | `./files` 已存在则跳过下载（`:315-319`） | ✅ |
| `prepare_install` | 每次 sed 覆盖同样 4 行；`hosts.example` 每次重建 | ✅（但抹掉手工改动） |
| `install_containerd` | 重新解包、重写 config、`systemctl enable --now` | ✅ |
| `load_ansible_image` | 重新 `nerdctl load`（同名镜像覆盖）、重新 `cp` | ✅ |
| `ensure_ansible` | 运行中 → `nerdctl restart`；已停止 → `rm -f` 后重建 | ✅（**不会更新挂载路径**：仓库路径变了要手动 `nerdctl rm -f ansible_deploy`） |
| `copy_ssh_key` | `ssh-keygen` 有 `when: not exists`；`authorized_key` 幂等 | ✅ |
| `configure-python` | `lineinfile` 幂等 | ✅ |
| `run_offline_repo` | `nerdctl rm -f nginx` 后重建；yum repo 已存在则跳过创建块（`roles/offline-repo/tasks/main.yml:57`） | ✅ |
| `ensure_kubernetes` | **已有任一节点 Ready 则整体跳过** | ✅（但集群半残时不会自愈） |
| `install_kubernetes` | 内含 `kubeadm reset -f`（`roles/k8s-v1.26/tasks/main-master.yml:41-43`、`common.yml:193-194`）→ **重建集群、销毁现有工作负载** | ⚠️ 破坏性 |
| `storage-nfs` / `storage-local` | `kubectl apply` 覆盖 | ✅ |
| `run_helm` | `helm repo remove` + `add --force-update`；chartmuseum `helm upgrade --install` | ✅ |
| `run_istio` | 先 `istioctl uninstall` + 删 `istio-system` 再装（`roles/istio/tasks/main.yml:24-64`） | ⚠️ 破坏性 |
| `run_monitor` | `helm_info` 已安装则跳过安装（`roles/common/tasks/helm-install.yml:2-32`） | ✅ |

**结论**：`setup.sh` 可在任意阶段失败后重跑；唯一需要人工介入的是 ① 手工改过 `hosts.example`（会被覆盖）、② 想真正重置 K8s（需自己 `kubeadm reset` + 清 `/data`）、③ 仓库路径变更（需 `nerdctl rm -f ansible_deploy`）。

---

## 5. ansible 容器

### 5.1 宿主侧容器 `ansible_deploy`（真正干活的）

由 `run_ansible()` 创建（`setup.sh:435-483`，其中 `path=$(pwd)`、`capath=/opt/.certs`，见 `setup.sh:50-51`）：

```bash
nerdctl run --name ansible_deploy \
  --workdir="/data" -d \
  -e "ssh_password=$ssh_pass" \
  --restart=always \
  -v /etc/localtime:/etc/localtime:ro \
  -v ~/.ssh:/root/.ssh \
  -v "$path:/data/one-ansible" \
  -v "$capath:$capath" \
  -v "$global_data_dir/docker-registry:$global_data_dir/docker-registry" \
  -v "$global_data_dir/gitee-ansible:/data/gitee-ansible" \
  ansible:7.0.0-amd64   # aarch64 为 ansible:7.0.0-arm64
  sleep 3155760000
```

要点：

| 项 | 值 | 证据 |
|---|---|---|
| 镜像 | `ansible:7.0.0-amd64` / `ansible:7.0.0-arm64`（本地 load，非远程拉取） | `setup.sh:440-444` |
| 镜像来源 | `files/ansible/<arch>/image.tar.gz*` 分片，`cat` 合并后 `nerdctl load` | `setup.sh:559-560,569-570` |
| 容器名 | `ansible_deploy` | `:448` |
| 工作目录 | `/data`（进容器后需 `-w /data/one-ansible`） | `:449` |
| 常驻方式 | `-d` + `sleep 3155760000`（≈100 年）+ `--restart=always` | `:450,463` |
| 重启方式 | **`nerdctl restart ansible_deploy`**（`ensure_ansible` 每次 setup.sh 都会重启一次） | `:413` |
| 挂载 | 见上；`HELM_BIN/KUBECTL_BIN/KUBECONFIG_DIR` 三行已注释 | `:459-461` |
| 附带 | `cp gdeploy /usr/local/bin/gdeploy && chmod +x`（宿主可直接用 `gdeploy`） | `:469` |
| 健康检查 | `sleep 2` 后 `nerdctl inspect -f '{{.State.Status}}'`，非 running 即 exit 1 | `:472-482` |

`gdeploy`（`gdeploy:1-78`）默认 `WORKDIR=/data/gitee-ansible`，不带参数进交互 shell，带参数透传给 `nerdctl exec -it -w $WORKDIR ansible_deploy "$@"`。

### 5.2 集群内 Deployment `ansible-deploy`（可选、setup.sh 不装）

`app-k8s-ansible.yml` → `roles/ansible`：

- 命名空间 `ansible`、Deployment 名 `ansible-deploy`、`strategy: Recreate`（`roles/ansible/templates/ansible-deploy.yml.j2:1-11`）
- 镜像 `{{ runtime_registry }}/{{ ansible.image }}:{{ ansible.tag }}`（`:20`），`ansible.image: gitee-prod/ansible-mcp`（`all-architecture.yml:231-232`）——**注意该变量没有 `tag` 定义**，模板会渲染成 `...ansible-mcp:`（未确认：可能依赖外部覆盖）
- `command: ["tail","-f","/dev/null"]`（`:29`）
- hostPath 挂载：`/data/gitee-ansible`、`/root/.kube/config`、`/data/gitee-package`（`:41-52`）
- 节点选择 `ansible-deploy: "true"`，由 role 给 kubectl 节点打标签（`roles/ansible/tasks/main.yml:14-19`）
- **`setup.sh` 从不调用它**：`run_ansible_deploy()`（`setup.sh:884-905`）引用未定义变量 `install_ansible`（`:888`），在 `set -o nounset` 下会直接崩溃，且 `main()` 里没有调用它 → 属于死代码。

---

## 6. 离线包处理

### 6.1 需要哪些离线包

README 只提"一个综合包"（`README.md:41-56`，约 8G，含容器镜像/Chart/ansible），仓库内无其清单文件，因此下列结构由**脚本与 role 的引用反推**：

```
⟨综合包⟩.tar.gz
└── one-ansible/                      # 完整 git 仓库（含 roles/*/files 下的二进制）
    ├── setup.sh / hosts_auto.example / group_vars/ / roles/ ...
    └── files/                        # ← setup.sh 强依赖（offline 缺则直接报错）
        ├── ansible/x86/image.tar.gz*         (分片，ansible 镜像)
        ├── ansible/arm64/image.tar.gz*
        ├── containerd/x86/{containerd-1.7.6.tgz, libseccomp-2.5.2-1.el8.x86_64.rpm,
        │                   docker-distribution-2.6.2-2.rpm,
        │                   config.toml.template, nerdctl.toml.template,
        │                   socat-1.7.3.2-8.p01.ky10.x86_64.rpm,
        │                   keyutils-1.6.3-4.ky10.x86_64.rpm}
        ├── containerd/arm64/{... aarch64 版}
        ├── kubernetes/{x86,arm64}/kubernetes-v1.26.tgz
        ├── nginx_image/{x86,arm64}/nginx.tar.gz*
        ├── cert_command/{x86,arm64}/{cfssl,cfssljson,...}
        ├── krew/{x86,arm64}/*
        ├── nginx-ha/{x86,arm64}/*
        └── yum-repo/<repo-dir>/yum-repo*     # 例：RedHat-7-x86_64/yum-repo.tar.gz(.aa,.ab...)
```

证据（逐条）：
- `setup.sh:510-514` containerd/libseccomp 路径；`:528-529` `config.toml.template`、`nerdctl.toml.template`；`:559-577` ansible/nginx_image/cert_command/kubernetes/krew/nginx-ha/docker-distribution；`:614` `files/yum-repo/$base_repo_dir/yum-repo*`；`roles/k8s-v1.26/tasks/common.yml:84,90,137`（socat/keyutils/kubernetes 包）；`roles/containerd/tasks/main.yml:64`。

**不在 `files/` 里的二进制**（随 git 克隆一起带来，sparse checkout 时被跳过，故本地看不到）——已用 `git ls-tree -r HEAD` 确认被 git 跟踪：

```
roles/helm/files/helm-v3.14.2-linux-amd64.tar.gz
roles/helm/files/helm-v3.14.2-linux-arm64.tar.gz
roles/istio/files/istio-1.19.8-linux-x86_64.tar.gz
roles/istio/files/istio-1.19.8-linux-aarch64.tar.gz
roles/helm-chartmuseum/files/chartmuseum-3.10.4.tgz
roles/helm-chartmuseum/files/images/{x86_64,aarch64}/chartmuseum.tar.gz
roles/kernel-parameters/files/{kernel-3.10.0-1160.el7.x86_64.rpm, linux-firmware-...rpm}
roles/lvscare/files/lvscare_4.0.0_linux_{x86_64,aarch64}.tar.gz
roles/monitor/files/node_exporter/{x86,arm64}/node_exporter-1.4.0.linux-*.tar.gz
roles/docker-registry_container/files/registry-2.tar.gz
plugins/kubernetes-core-1.1.1.tar.gz
```

**另外要求（不在 `files/`、setup.sh 也不检查）**：

| 路径 | 内容 | 证据 |
|---|---|---|
| `/data/docker-registry/` | **预置的 registry 存储**（`docker/registry/v2/repositories/...`），否则离线集群 `ImagePullBackOff` | `roles/docker-registry/templates/config.yml.j2:9`（rootdirectory）；`roles/common/tasks/copy-registry.yml` 全注释 → 无任何镜像导入逻辑；`客户现场前准备.md:50-55` |
| `/data/chartmuseum/*.tgz` | 业务 chart 包，会被上传到 chartmuseum `/api/charts` | `roles/helm-chartmuseum/tasks/chartmuseum-helm.yml:52-66`；`group_vars/all.yml:53` |
| `/data/gitee-ansible/` | 后续产品部署用的仓库（容器里挂成同名目录） | `setup.sh:47,458` |

> **未确认**：综合包是否真的包含 `/data/docker-registry` 与 `/data/chartmuseum` 的预置内容——仓库内没有打包脚本（`package.yml` 只生成镜像/Chart 清单），只能从 `客户现场前准备.md` 与"不做 copy-registry"反推。**上线前必须向交付方确认**，或现场执行 §9 的离线自检。

### 6.2 解压位置与步骤

```bash
# 目标服务器（首台 master，root）
mkdir -p /data
tar xf ⟨综合包文件名⟩.tar.gz -C /data
ls -d /data/one-ansible /data/one-ansible/files /data/docker-registry /data/chartmuseum /data/gitee-ansible
```
（README:53-56 只写了 `mkdir /data` + `tar xvf ... -C /data`；`/data/docker-registry`、`/data/chartmuseum` 为本文补充的自检项）

### 6.3 关键 role：offline-repo 与 offline-installed.yml

- `offline-installed.yml`（22 行）只做两件事：
  1. 对 `cluster` 组每台机器执行 `detect-repo-dir.sh` 得到 `node_repo_dir`，为空则 `fail`（`:1-16`）；
  2. 对 `offline_repo` 组执行 `offline-repo:nginx`（装 nginx 容器、按需解压异构源、发布 yum 源）（`:18-22`）。
- `roles/offline-repo/files/detect-repo-dir.sh`：把 `OS + ARCH` 映射成目录名，例如
  `RedHat-7-x86_64`、`RedHat-8-x86_64`、`RedHat-7-aarch64`、`Rocky-x86_64`、`KyLin-V10-x86_64`(`Kylin-V10-x86_64`)、`Kylin Linux Advanced Server-V10-aarch64`、`Uos-v20-*`、`Ubuntu-22-*`、`openEuler-21-x86_64`/`openEuler-22-aarch64`、`OpenEuler-20-x86_64`、`Kos-56-*`（`:26-44`）。
  ⚠️ 该脚本**不识别"Kylin V10 SP1 terce"以外的细节**；`setup.sh:253` 的 kylin 判定（含 `grep -qi Kylin /etc/os-release`）比 `detect-repo-dir.sh:14`（只看 `/etc/kylin-release`）宽，二者可能不一致（未确认现场影响）。
- `roles/offline-repo/tasks/main.yml`：非 Debian → 备份并禁用 `/etc/yum.repos.d/*.repo`（`:38-40`）→ 写 `offline.repo`（`:46-50`）→ `yum clean all` + `yum repolist offline`（`:52-56`）；Debian 系走 apt 分支（`:59-105`）；最后把 `<offline_repo[0]>  <yum.offline_repo_domain>` 写入 `/etc/hosts`（`:120-125`，domain 默认 `yumrepo.gitee.local`，`all.yml:162`）。
- `roles/offline-repo/tasks/nginx.yml`：`unarchive yum-repo.tgz → /data`（`:87-90`）→ 解压异构架构源（`:92-104`）→ 载入 nginx 镜像（`:106-117`）→ `nerdctl rm -f nginx` 后重建，暴露 `5000`（registry 反代）与 `6789`（yum 源）端口（`:126-138`）。

### 6.4 离线包缺失时的报错（照单核对）

| 缺失内容 | 报错文本 | 位置 |
|---|---|---|
| `./files` 目录缺失/为空 | `The "files" directory is missing or empty. Please check your offline package.` | `setup.sh:344-347` |
| 宿主 OS/架构匹配不到源目录 | `[ERROR] Cannot match offline repo dir for deploy host (OS=<OS> ARCH=<ARCH>)` | `setup.sh:610-613` |
| 某节点匹配不到 | `Cannot match offline repo directory for <host> (unsupported OS/arch in detect-repo-dir.sh)` | `roles/offline-repo/tasks/main.yml:12-14`、`offline-installed.yml:13-16` |
| `files/ansible/<arch>/image.tar.gz*` 缺失 | `cat: ... No such file`（errexit 直接退出，无友好提示） | `setup.sh:559` |
| `containerd-1.7.6.tgz` 缺失 | `tar: ... Cannot open` | `setup.sh:523` |
| `kubernetes-v1.26.tgz` 缺失 | `Could not find or access '.../files/kubernetes/x86/kubernetes-v1.26.tgz'` | `roles/k8s-v1.26/tasks/common.yml:135-139` |
| `/data/docker-registry` 为空 | **不报错**，但 K8s Pod 全部 `ImagePullBackOff` | 无校验（最大坑） |
| `/data/chartmuseum` 无 chart | chartmuseum 上传循环为空，`helm install` 时 `chart not found` | `chartmuseum-helm.yml:52-66`；`common/tasks/helm-install.yml:32` |
| online 下载失败 | `[ERROR] Failed to download files package` | `setup.sh:310-313` |

---

## 7. 在线依赖

`--type online` 需要访问：

| 依赖 | 用途 | 默认值 | 证据 |
|---|---|---|---|
| `files_package_url` | 下载 `files` 资源包（含 containerd/k8s 二进制、yum 源、ansible 镜像） | `http://su.bcebos.com/gitee-suzhou/.../files_2598daa.tgz?authorization=bce-auth-v1%2F...%2F2026-11-02T08%3A03%3A35Z%2F...` | `setup.sh:53`；下载 `:307` |
| 镜像仓库 | 拉取 `gitee-prod/*` 全部镜像 | `docker-hub.gitee.work`（`--registry-url` 可覆盖） | `setup.sh:148,340`；`all-architecture.yml:4,277+` |
| Chart 仓库 | vm/grafana/clickhouse 等 chart | `https://osc.gitee.work/repo/api/helm/gitee-helm-prod`（`--chart-url` 可覆盖） | `setup.sh:149,338`；`roles/helm-chartmuseum/tasks/nexus.yml:22-23` |
| 离线 yum 源 | online 模式**也**要装（`run_offline_repo` 无分支），源包来自 `files/yum-repo` | 本机 nginx `:6789` | `setup.sh:936` |
| NTP | `ntp.ntsc.ac.cn` | `group_vars/all.yml:68` | — |

> ⚠️ 上面的 `files_package_url` 带**签名过期时间**（`2026-11-02T08:03:35Z`）。当前时间（2026-12-02）已过期，该 URL 极可能返回 403；而 `curl -C -` 不加 `--fail` 时对 HTTP 错误仍返回 0，脚本会把错误页存成 `files.tgz`，接着 `tar xf` 失败（`setup.sh:307-308`），报错信息不直观。**在线部署前必须替换该 URL 或改走离线。**（是否已失效：未验证，仅依据 URL 内的时间戳推断）

覆盖方式与生效范围：

```bash
# 仅 online 生效（写 runtime_registry）
--registry-url ⟨镜像仓库域名或 IP:端口⟩
# 两种模式都生效（写 chart_registry_url）
--chart-url ⟨https://host/repo-path 或 http://IP:38080⟩
# offline 下 registry 地址由 --registry-ip 决定（写 inventory [registry] → runtime_registry_server: <ip>:5000）
```

---

## 8. 变量与 inventory

### 8.1 `group_vars/all.yml` 关键变量

| 变量 | 默认值 | 含义/影响 | 行 |
|---|---|---|---|
| `global_data_dir` | `/data` | 数据根目录（§4.5） | 2 |
| `dryrun` | `no` | 只渲染不安装 | 4 |
| `install_dir` | `~/gitee-deploy` | 远端安装目录（root 下即 `/root/gitee-deploy`，放 yaml/values/helm/istio） | 6 |
| `del_sysctl` | `true` | 清空已有 sysctl（备份到 /tmp） | 8 |
| `ipv6_disabled` | `true` | 关闭 IPv6 | 10 |
| `docker_registry_tar_type` | `yes` | "tar 模式"；**但对应任务已整体注释，实际无作用** | 12；`roles/common/tasks/copy-registry.yml` |
| `k8s_install_ha` | `false` | setup.sh 按 `--ha` sed 它 | 14,`setup.sh:674,680` |
| `yum_repo_auth` | `true` | yum 源开启 basic auth | 16 |
| `offline_repo_httpsTF` | `true` | yum 源走 https（6789） | 18 |
| `offline_image_registry_httpsTF` | `true` | registry 走 https（5000） | 20 |
| `new_node_passwd` | `"服务器密码"` | 扩容时新节点 root 密码（占位符，必须改） | 22 |
| `offline_repo_base_dir` | `RedHat-7-x86_64` | 部署机基准源目录，setup.sh 自动 sed（`:615`） | 24 |
| `install_type` | `online` | setup.sh 每次 sed 改写 | 27 |
| `chart_registry` | `osc-nexus` | helm repo 名（online: `osc-nexus`，offline: `local-chartmuseum`） | 29 |
| `chart_registry_url` | `https://osc.gitee.work/repo/api/helm/gitee-helm-prod` | 仅 nexus 用 | 31 |
| `k8s_control_plane_endpoint` | `kubernetes.gitee.local` | kubeadm `controlPlaneEndpoint`（各 master 写 /etc/hosts） | 35；`roles/k8s-v1.26/tasks/main-master.yml:22-27` |
| `lvscare_enable` | `true` | HA VIP | 36 |
| `runtime_registry_server` | `docker-hub.gitee.work` | 上游镜像仓库（offline 改成 `<registry ip>:5000`） | 38 |
| `runtime_registry_username/password` | `gitee`/`gitee` | 拉取/推送镜像与 k8s secret 用 | 39-40 |
| `runtime_registry` | `hub.gitee.local:5000` | **各 workload 实际使用的仓库前缀** | 41 |
| `registry_port` | `5000` | nginx 反代 registry 端口 | 45 |
| `insecure_registries` | `[]` | 非 https 仓库（写 daemon.json / containerd certs.d） | 49 |
| `chartmuseum_port` | `38080` | chartmuseum 容器端口（offline 的 `chart_registry_url` 用它） | 51 |
| `chartmuseum_data_dir` | `{{global_data_dir}}/chartmuseum` | 业务 chart 存放目录（离线包里预置） | 53 |
| `chartmuseum_namespace` | `chartmuseum` | — | 55 |
| `chartmuseum_nodeport` | `32080` | chartmuseum NodePort（helm repo 实际 URL） | 57 |
| `chartmuseum_pvc_size` | `8Gi` | — | 59 |
| `runtime` | `k8s` | — | 61 |
| `namespace` | `gitee` | — | 63 |
| `chrony_server` | `ntp.ntsc.ac.cn` | 时间源 | 68 |
| `kubectl_ntp_ip` | `{{ groups['masters'][0] }}` | 备用时间源 | 69 |
| `dns_nameserver` | `114.114.114.114` | resolv.conf 为空时写入 | 71 |
| `local_path` | `{{global_data_dir}}/local-path-provisioner` | local-path 数据目录 | 74 |
| `nfs.*` | `namespace: nfs`；`server.share_directory: /data/nfs-fileshare`；`client.mount_ver: 4.1`；`mount_opts: [noresvport,noatime]`；`process_number:16`；`async:true` | NFS server/client | 76-92 |
| `nfs_server` | `local` | 为 `local` 时取 `groups.nfs_server[0]` | 94；`roles/nfs/k8s-storageclass/tasks/main.yml:8-12` |
| `nas.*` | `share_directory: /gitee`；`mount_ver: 3` | NAS 存储（手动 playbook） | 104-115 |
| `docker.data_dir` / `docker.registry_data_dir` | `/data/docker` / `/data/docker-registry` | registry 存储根（离线预置点） | 119-120 |
| `containerd.data_dir` | `/data/containerd` | — | 125 |
| `kubelet.data_dir` | `/data/kubelet` + 驱逐阈值/预留 | — | 128-137 |
| `etcd.data_dir` | `/data/etcd-data` | — | 140 |
| `k8s_network` | `calico` | main-master 用它选 yaml | 143；`main-master.yml:105` |
| `k8s_secret_name` | `osc-nexus-hub` | imagePullSecret 名 | 146 |
| `k8s_create_secret` | `yes` | 是否创建 secret | 148 |
| `k8s_master_untaint` | `yes` | 单机时 master 可调度 | 150；`runtime-k8s-v1.26.yml:70-71` |
| `k8s_master_ha_untaint` | `no` | HA 时 master 可调度 | 152 |
| `storageclass` | `managed-nfs-storage` | **监控、日志、chartmuseum、grafana 的 PVC 都用它** | 154 |
| `release_registry` | `docker-hub.gitee.work` | 打包时上游仓库 | 157 |
| `yum.offline_repo_domain` | `yumrepo.gitee.local` | 写 /etc/hosts | 162 |
| `yum.offline_repo_port` | `6789` | — | 164 |
| `yum.auth_basic.*` | `gitee` / `<yum-auth-password>` | yum 源账号 | 165-169 |
| `cert.path` | `/opt/.certs` | CA 目录（宿主与容器共享挂载） | 173 |
| `cert.ca.*` | CN=`Gitee Root CA`，AUTO_CN=`*.gitee.local`，15 年 | — | 174-185 |

运行时由 playbook 追加/改写的变量：

| 变量 | 写入者 | 行 |
|---|---|---|
| `ansible_python_interpreter` | `configure-python.yml`（按 `distribution` + 架构选 `/usr/bin/python` 或 `/usr/bin/python3`） | `configure-python.yml:37-58` |
| `offline_repo_base_dir` | `setup.sh:615` | — |
| `install_type`/`chart_registry`/`chart_registry_url`/`runtime_registry`/`runtime_registry_server` | `setup.sh:334-366` | — |

### 8.2 inventory 分组含义（`hosts_auto.example` → `hosts.example`）

| 组 | 含义 | 是否必填 | 证据 |
|---|---|---|---|
| `[kubectl]` | 执行 `kubectl` 的节点（一般 master1） | 必填（默认 master） | `hosts.example:1-3` |
| `[masters]` | K8s 首个 master | **必填** | `:5-7` |
| `[nfs_server]` | NFS server 节点 | 必填（默认 master） | `:9-11` |
| `[offline_repo]` | 离线 yum 源节点 | 必填（默认 master） | `:13-15` |
| `[registry]` | 镜像仓库节点；offline 从这里取 IP 拼 `runtime_registry_server` | offline 必填 | `:17-19`；`setup.sh:355-365` |
| `[nodes]` | worker 节点（**master 不能写这里**；单机留空） | 单机可空 | `:21-24` |
| `[other_master]` | HA 的其它 master（不含首台） | HA 时填 | `:26-29` |
| `[new_nodes]` | 扩容新增节点（架构自动探测，支持异构） | 扩容时填 | `:31-32`；`hosts.example:31` |
| `[cluster:children]` | `masters + other_master + nodes` 的合组 | 固定 | `:34-37` |
| `[vip]` | HA 虚拟 IP（默认 `192.168.88.48`） | HA 必填 | `:39-40` |
| `[nginx_ha]` | nginx+keepalived 节点（`role=master/backup`） | 手动 playbook | `:44-46` |
| `[backup_dkron]` / `[backup_rsync]` | dkron 备份平台/rsync 源 | 手动 playbook | `:48-54` |
| `[node_exporter]` | 非 K8s 主机装 node-exporter | 手动 playbook | `:56-58` |

注意：`ssh-access.yml` 用 `groups['all']`（`ssh-access.yml:6`），**所有分组里的主机都会收到免密公钥**；但 `[vip]`（虚拟 IP）在第二个 play 被排除（`:44`）。

---

## 9. 验证

### 9.1 集群

```bash
# 目标服务器 shell
kubectl get node
# 期望：每台 STATUS=Ready，ROLES 含 control-plane（单机）/ control-plane + worker

kubectl get po -A
# 期望：kube-system 下 calico-*/coredns-*/etcd-*/kube-apiserver-*/
#       kube-controller-manager-*/kube-proxy-*/kube-scheduler-*/metrics-server-* 全 Running
#       local-path-storage 下 local-path-provisioner-* Running
#       nfs 下 nfs-client-provisioner-* Running
#       monitor 下 grafana-*/vm-* Running
#       chartmuseum 下 chartmuseum-* Running（offline）
#       ansible 下 ansible-deploy-*（仅当手动装了 app-k8s-ansible.yml）

kubectl get sc
# 期望：managed-nfs-storage（nfs）与 local-path（local-storage）
# 参考：README.md:113-145
```

### 9.2 存储

```bash
kubectl get sc
kubectl -n nfs get po
kubectl get pvc -A          # 期望 grafana/chartmuseum 等 PVC 为 Bound
kubectl -n local-path-storage get po
showmount -e ⟨master-ip⟩    # NFS server 导出 /data/nfs-fileshare
```

### 9.3 镜像仓库（本机 registry，仅 offline）

```bash
nerdctl ps | grep -E 'nginx|ansible_deploy'
curl -k -u gitee:<registry-password> https://⟨master-ip⟩:5000/v2/_catalog | head
# 期望返回 {"repositories":["gitee-prod/...", ...]}；空则表示 /data/docker-registry 未预置（§6.4）
```
证据：`roles/docker-registry/tasks/https_proxy.yml:26-27`（basic auth）、`roles/docker-registry/templates/docker_registry.conf.j2:11-46`（5000 ssl + 允许 cluster 网段）。

### 9.4 chart 仓库（helm）

```bash
helm repo list
# offline 期望：local-chartmuseum  http://⟨master-ip⟩:32080
# online  期望：osc-nexus          https://osc.gitee.work/repo/api/helm/gitee-helm-prod
helm search repo ⟨chart_registry⟩/grafana   # 能列出 chart 即正常
curl -s http://⟨master-ip⟩:32080/health     # 期望 200
```
证据：`roles/helm-chartmuseum/tasks/chartmuseum-helm.yml:42-50,79-83`；`nexus.yml:22-23`。

### 9.5 监控 / 日志

```bash
kubectl -n monitor get po
# 浏览器：http://⟨master-ip⟩:30091/grafana/   admin / <default-monitor-password>
#   （README:210 写的是 http://<ip>/grafana，需 80 端口网关才成立，见 §12）
# vmui：http://⟨master-ip⟩:30091/... 或 vmselect NodePort（未逐一确认，见 §12）
kubectl -n journal get po          # 仅当 --journal true
```
证据：`roles/monitor/templates/grafana-values.yaml.j2:13-25`（adminUser/Password、NodePort 30091、root_url `/grafana/`）。

### 9.6 离线 yum 源

```bash
curl -k -u gitee:<yum-auth-password> https://⟨master-ip⟩:6789/ | head
yum repolist | grep offline        # 被部署节点上应能看到 offline 源
```
证据：`roles/offline-repo/templates/offline_repo.conf.j2:1-38`；`group_vars/all.yml:160-169`。

### 9.7 ansible 容器

```bash
nerdctl ps -a --format '{{.Names}}\t{{.Status}}' | grep ansible_deploy
nerdctl exec ansible_deploy ansible --version
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible --version; ansible-inventory --list >/dev/null && echo inventory-ok"
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible all -m ping"
nerdctl exec ansible_deploy ls /data/          # 期望 one-ansible/ gitee-ansible/
```
证据：`setup.sh:440-464`；`ansible.cfg:2-7`。

---

## 10. 常见坑（README/脚本显式警告 + 代码事实）

| # | 坑 | 依据 | 建议 |
|---|---|---|---|
| 1 | 所有节点**主机名必须唯一** | `README.md:11`；检查脚本 `roles/pre-install-check/tasks/check-hostname.yml` 但**未被 setup.sh 调用** | 部署前手工跑 `ansible-playbook pre-install-check.yml`（容器内）或用 `hostnamectl set-hostname` 统一命名 |
| 2 | 内核 ≥ 4.0；建议 CentOS 7.6/7.9、Kylin V10 SP2/SP3 | `README.md:13,19-26` | `uname -r` 预检 |
| 3 | **必须是干净系统**，不要自装 docker/containerd | `README.md:14` | 已装 containerd 会被 `ensure_containerd` 复用；已装 docker 会冲突（`runtime-k8s-v1.26.yml:26-28` 相关 docker 任务已注释） |
| 4 | 必须 root | `README.md:12`；`ansible.cfg:3` | — |
| 5 | 首台 master 需能免密到其它节点；脚本用密码建免密 | `README.md:31`；`setup.sh:588` | 若客户禁止 root 密码登录，需改为手工预置公钥并跳过 `copy_ssh_key` |
| 6 | **`hosts.example` 每次被覆盖** | `setup.sh:202-208` | 需要自定义分组时改 `hosts_auto.example` 或跑完 setup.sh 再改 `hosts.example` 并只跑 playbook |
| 7 | **`--install_istio/--install_helm/--install_nfs_client/--basicapp` 都会让脚本打印帮助并退出 0（什么都不做）** | `setup.sh:91` vs `:117-119`、`:129` | 不要传这些参数；istio 用 §11.3 的手工方式 |
| 8 | `--type` 只认 `online`，写错值（如 `--type Online`）会静默走 offline | `setup.sh:146,328` | 严格小写 |
| 9 | `--registry-url` 在 offline 下无效 | `setup.sh:366` | offline 用 `--registry-ip` |
| 10 | `--gitee/--apm` 无任何效果 | `setup.sh:28-29`（无引用） | gitee 产品部署走 gitee-ansible |
| 11 | 在线 `files_package_url` 带过期签名 | `setup.sh:53`（`2026-11-02`） | 换 URL 或改走离线 |
| 12 | **offline 的 registry 内容不会自动导入** | `roles/common/tasks/copy-registry.yml` 全注释 | 必须预置 `/data/docker-registry`，否则全体 `ImagePullBackOff` |
| 13 | chartmuseum 的 PVC 用 `storageclass: managed-nfs-storage` | `roles/helm-chartmuseum/templates/chartmuseum-values.yaml.j2:37`；`all.yml:154` | 若 `--nfs false`，必须把 `storageclass` 改成 `local-path`（同理影响 monitor/journal） |
| 14 | 重跑会 `kubeadm reset -f`（若节点还不 Ready）→ 销毁集群 | `roles/k8s-v1.26/tasks/main-master.yml:41-43`；`setup.sh:657` | 已有集群就别再跑 `setup.sh`，只跑需要的 playbook |
| 15 | `run_offline_repo` 会 `mv /etc/yum.repos.d/*.repo /etc/yum.repos.d/backup` | `roles/offline-repo/tasks/main.yml:38-40` | 保留了备份，但客户原有源会被停用 |
| 16 | istio 安装会先卸载再删 `istio-system` | `roles/istio/tasks/main.yml:24-64` | 重跑会重建 istio，业务网关需重新配置 |
| 17 | 日志里有明文密码 | `setup.sh:591` | 部署完成后清理 `log/ansible.log` |
| 18 | 端口/路径硬编码，**同机不能装两套环境** | `hosts_auto.example:39-40`（vip 固定 `192.168.88.48`）、`all.yml:45,57,164`、容器名 `ansible_deploy`/`nginx`、数据目录 `/data/*` | 一套环境一台（组）机器；多套需改端口/VIP/目录/容器名 |
| 19 | `[vip]` 固定 192.168.88.48，HA 时必须与客户网段一致 | `hosts_auto.example:39-40` | HA 前手工改 `hosts_auto.example` 或部署后改 `hosts.example` |
| 20 | 容器挂载在创建时固定，仓库换路径后 `restart` 不生效 | `setup.sh:413`（只 restart） | `nerdctl rm -f ansible_deploy` 后重跑 |

---

## 11. 命令手册

> 约定：`⟨...⟩` 为需替换的值；每条命令标注执行位置。
> **执行位置图例**：`[目标服务器]` = 首台 master 的 root shell；`[容器内]` = `nerdctl exec ... ansible_deploy`；`[本机]` = 运维 agent 所在机器（通过 SSH 下发）。

### 11.1 公共准备（online / offline 都要）

```bash
# [本机] 连通性
ssh -o StrictHostKeyChecking=no root@⟨master-ip⟩ 'hostname; uname -r; cat /etc/os-release | head -3; df -h / /data 2>/dev/null'

# [目标服务器] 预检（root）
hostname                                  # 各节点必须唯一
uname -r                                  # ≥ 4.0
free -g; df -h /data                      # 参考 4C/8G、/data ≥200G
cat /etc/redhat-release 2>/dev/null || cat /etc/os-release
getenforce 2>/dev/null; systemctl is-active firewalld 2>/dev/null
which getopt curl tar envsubst nerdctl kubectl

# [目标服务器] 目录与仓库
mkdir -p /data && cd /data
git clone -b ⟨branch⟩ ⟨one-ansible 仓库地址⟩ one-ansible
git clone ⟨gitee-ansible 仓库地址⟩ gitee-ansible          # 供后续产品部署
ls -d /data/one-ansible /data/gitee-ansible
```

### 11.2 online 部署

```bash
# [目标服务器] 进入仓库（必须在仓库根目录执行，脚本用相对路径）
cd /data/one-ansible

# [目标服务器] 单机（只有 1 台 master，无 worker）
bash setup.sh -p '⟨root密码⟩' --type online --ha false \
  --master-ip ⟨master-ip⟩

# [目标服务器] 1 master + 2 worker
bash setup.sh -p '⟨root密码⟩' --type online --ha false \
  --master-ip ⟨master-ip⟩ \
  --node-ip ⟨node1-ip⟩,⟨node2-ip⟩

# [目标服务器] 自定义在线仓库（客户有内网镜像/Chart 代理时）
bash setup.sh -p '⟨root密码⟩' --type online --ha false \
  --master-ip ⟨master-ip⟩ --node-ip ⟨n1⟩,⟨n2⟩ \
  --registry-url ⟨docker-hub.gitee.work 或 IP:5000⟩ \
  --chart-url ⟨https://host/repo/api/helm/gitee-helm-prod⟩

# [目标服务器] 只要下载 files 资源包（不部署），便于先验证网络
bash setup.sh download_files
ls -d ./files && du -sh ./files

# [目标服务器] 日志
tail -f ./log/ansible.log
```

### 11.3 offline 部署

```bash
# [目标服务器] 1) 解压综合包到 /data
mkdir -p /data
tar xf ⟨综合包⟩.tar.gz -C /data

# [目标服务器] 2) 离线自检（缺任何一项都会在部署中途失败）
ls -d /data/one-ansible/files
ls /data/one-ansible/files/ansible/$( [ "$(uname -m)" = x86_64 ] && echo x86 || echo arm64 )/image.tar.gz*
ls /data/one-ansible/files/containerd/$( [ "$(uname -m)" = x86_64 ] && echo x86 || echo arm64 )/containerd-1.7.6.tgz
ls /data/one-ansible/files/kubernetes/$( [ "$(uname -m)" = x86_64 ] && echo x86 || echo arm64 )/kubernetes-v1.26.tgz
ls /data/one-ansible/files/yum-repo/                       # 应含 RedHat-7-x86_64/ 等目录
ls /data/one-ansible/roles/helm/files/helm-v3.14.2-linux-*.tar.gz
ls /data/one-ansible/roles/istio/files/istio-1.19.8-linux-*.tar.gz
ls /data/one-ansible/roles/helm-chartmuseum/files/chartmuseum-3.10.4.tgz
ls /data/docker-registry/docker/registry/v2/repositories   # 空 → 必须先补镜像，否则必失败
ls /data/chartmuseum/*.tgz                                 # 业务 chart

# [目标服务器] 3) 部署
cd /data/one-ansible
bash setup.sh -p '⟨root密码⟩' --type offline --ha false \
  --master-ip ⟨master-ip⟩ \
  --node-ip ⟨node1-ip⟩,⟨node2-ip⟩

# [目标服务器] 4) 指定 registry / NFS 在别的主机时
bash setup.sh -p '⟨root密码⟩' --type offline --ha false \
  --master-ip ⟨master-ip⟩ --node-ip ⟨n1⟩,⟨n2⟩ \
  --registry-ip ⟨registry-ip⟩ --nfs-ip ⟨nfs-ip⟩ --repo-ip ⟨repo-ip⟩ --kubectl-ip ⟨master-ip⟩

# [目标服务器] 5) HA（3 master）
bash setup.sh -p '⟨root密码⟩' --type offline --ha true \
  --master-ip ⟨m1-ip⟩ --other-master-ip ⟨m2-ip⟩,⟨m3-ip⟩ \
  --node-ip ⟨n1-ip⟩,⟨n2-ip⟩
# 注意：HA 还需 [vip] 正确（默认 192.168.88.48，见 hosts_auto.example:39-40），
#       nginx/keepalived 需另跑 runtime-nginx-ha.yml（README.md:288-330）
```

### 11.4 部署后补装（不走 setup.sh，避免覆盖 hosts.example）

```bash
# [目标服务器] 环境变量（后续命令复用）
export MASTER=⟨master-ip⟩

# [目标服务器] 进容器交互 shell
nerdctl exec -it -w /data/one-ansible ansible_deploy /bin/sh
# 或使用安装好的助手（默认 workdir /data/gitee-ansible）
gdeploy -w /data/one-ansible

# [容器内] 安装 istio（默认不装，且 CLI 无法开启）
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./runtime-istio.yml"

# [容器内] 安装监控 / 日志 / local-path / NFS / NAS
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./app-k8s-monitor.yml"
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./app-k8s-journal.yml"
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./storage-local.yml"
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./storage-nfs.yml"
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./storage-nas.yml"

# [容器内] 非 K8s 主机装 node-exporter（先改 hosts.example 的 [node_exporter]）
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./node-exporter.yml"

# [容器内] 扩容：先改 hosts.example 的 [new_nodes] 与 group_vars/all.yml 的 new_node_passwd
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./runtime-k8s-add-node.yml"

# [容器内] 主机名/资源预检（setup.sh 不会自动跑）
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./pre-install-check.yml"
```

### 11.5 集群内 ansible-deploy（可选，需手工触发）

```bash
# [目标服务器] 现网未验证：all-architecture.yml 缺少 ansible.tag，可能渲染成空 tag
kubectl get deploy -n ansible
nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./app-k8s-ansible.yml"
kubectl -n ansible get po -o wide
```

### 11.6 验证与交付检查（一条龙）

```bash
# [目标服务器]
kubectl get node -o wide
kubectl get po -A -o wide | grep -v Running | grep -v Completed   # 期望为空
kubectl get sc
kubectl get pvc -A
nerdctl ps --format '{{.Names}}\t{{.Status}}'
nerdctl exec ansible_deploy ansible --version
helm repo list
curl -sk http://⟨master-ip⟩:32080/health -o /dev/null -w '%{http_code}\n'   # offline 期望 200
curl -sk -u gitee:<registry-password> https://⟨master-ip⟩:5000/v2/_catalog | head -c 200    # offline
curl -sk -u gitee:<yum-auth-password> https://⟨master-ip⟩:6789/ -o /dev/null -w '%{http_code}\n'
echo "grafana: http://⟨master-ip⟩:30091/grafana/  admin/<default-monitor-password>"
```

---

## 12. 未确认项与差异清单

### 12.1 setup.sh ↔ README 差异（**一律以脚本为准**）

| 主题 | README 说法 | 脚本事实 |
|---|---|---|
| istio 默认 | "默认将会部署 … istio …"（`README.md:78`） | `install_istio="false"`（`setup.sh:23`）→ **默认不装** |
| `--install_istio` | usage 写"默认: true"（`setup.sh:67`，README 甚至没列） | 默认 false 且 getopt 不接受该参数（`:91`） |
| `--basicapp` | README `-h` 片段列出（`README.md:92`） | 无 case 分支 → 触发 usage + `exit 0`（`:129`） |
| `--gitee` | "是否安装 Gitee（默认: true）"（`README.md:97`） | 解析后从未使用（无 gitee playbook） |
| README 参数表 | 只列 4 个参数（`README.md:71-76`） | 实际支持 17 个（§4.1） |
| grafana 访问 | `http://<首个master ip>/grafana`（`README.md:210`） | 模板为 NodePort **30091** + `root_url=http://<domain>:30091/grafana/`（`grafana-values.yaml.j2:18,24`）→ 80 端口路径需额外网关 |
| 监控 vmui | `http://<ip>/select/0/vmui`（`README.md:212`） | 未在模板中找到该路径映射（依赖 vmselect service 或网关），**未确认** |
| 离线包内容 | "综合包 … 包含容器镜像、Chart包、ansible，解压至 /data"（`README.md:41-50`） | 脚本额外强依赖 `/data/docker-registry` 预置与 `/data/chartmuseum/*.tgz`，README 未提（§6.1） |

### 12.2 明确未确认（仓库内无证据）

1. **综合包的精确目录清单**：仓库无打包脚本（`package.yml` 只输出镜像/Chart 清单），`/data/docker-registry`、`/data/chartmuseum` 是否随包提供需向交付方确认。
2. **`files_package_url` 是否已失效**：URL 内签名过期时间 `2026-11-02T08:03:35Z`，当前（2026-12-02）已过期；未实际请求验证。
3. **`group_vars/runtime-k8s/all-architecture.yml` 的 `ansible.tag` 缺失**（`:231-232` 只定义 `image`）→ `app-k8s-ansible.yml` 渲染出的镜像可能无 tag。是否需要外部 `-e` 覆盖：未确认。
4. **`plugins/kubernetes-core-1.1.1.tar.gz`** 在仓库内存在，但 setup.sh/roles 均无安装该 collection 的动作；`roles/common/tasks/helm-install.yml:2-6` 用 `kubernetes.core.helm_info` → 推测 ansible 镜像内已预装，**未验证**。
5. **物理 MySQL/PostgreSQL 部署**：README:5 声称支持，但 `roles/` 下无 mysql/postgres role（仅有 `group_vars/middleware/*` 与监控面板）。实际可能由 gitee-ansible 侧完成 —— 未确认。
6. **HA 细节（README-HA.md）**：`README.md:3` 链接的 `README-HA.md` 不在本次 sparse checkout 中，`--ha true` 后 nginx/keepalived、vip、etcd 多实例的完整流程未覆盖。
7. **`detect-repo-dir.sh` 与 `setup.sh:get_arch` 的 OS 判定差异**（kylin 判定条件不同；`RedHat8` 只有 `RedHat-8-x86_64` 有目录映射，arm 无）→ 异构集群可能落到 "Cannot match offline repo directory"。
8. **`--type online` 时 K8s 组件镜像的认证**：`docker-hub.gitee.work` 是否需要 `docker login`（`runtime_registry_username/password` 只用于创建 k8s secret 与本地 registry basic auth），containerd 侧未配置凭据 → 若该仓库需鉴权，online 部署会失败。未确认。
9. **monitor/journal 的 `helm repo update` 依赖外网**：`roles/common/tasks/helm-install.yml:24-27` 无条件 `helm repo update`；offline 下若 repo 不可达可能失败（实际 chartmuseum 本地 repo 应可 update）。未实测。

---

## 13. 给 agent 的最小执行建议（TL;DR）

1. **单机/多机最小可用（offline，POC 常用）**
   `tar xf 综合包 -C /data` → `cd /data/one-ansible` → `bash setup.sh -p '<pw>' --type offline --ha false --master-ip <m1> [--node-ip <n1,n2>]`
   → 验证 `kubectl get node`（Ready）、`kubectl get po -A`（全 Running）、`curl :32080/health`、`helm repo list`、`nerdctl exec ansible_deploy ansible --version`。
2. **不要传** `--install_istio` / `--install_helm` / `--install_nfs_client` / `--basicapp`（会静默打印帮助并退出 0）。
3. **istio 用补装方式**：`nerdctl exec -w /data/one-ansible ansible_deploy /bin/sh -c "ansible-playbook ./runtime-istio.yml"`。
4. **部署 gitee 产品**：先 `git clone gitee-ansible /data/gitee-ansible`（容器内 `/data/gitee-ansible` 已挂载），再用 `gdeploy`（默认 workdir 即 `/data/gitee-ansible`）执行 gitee-ansible 的 playbook。
5. **失败重跑**安全，但注意 ① `hosts.example` 会被重建 ② 集群未 Ready 时重跑会 `kubeadm reset`。
