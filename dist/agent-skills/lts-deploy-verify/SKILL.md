---
name: "lts-deploy-verify"
description: "部署验收与报告技能。当基础环境或应用部署完成后加载；负责检查节点、命名空间内 Pod/Job 状态、Helm release、网关与域名访问、可选接口自动化，并产出 report.md 与用户可读的验收结论。"
compatibility: "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
metadata:
  version: "1.1.0"
  homepage: "https://github.com/kwaisu/lts-deploy"
  tags: "deployment,ansible,gitee,lts"
---

# 验收与报告

验收分三层，**每层都要有结论**：基础环境（节点/系统组件）→ 应用（Pod/Helm/初始化 Job）→ 访问入口（网关/域名/接口）。只有全部通过才能说"部署完成"，否则按失败项报告。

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

- 本阶段日志名：`90-verify.log`
- **远端命令一律用 `lts_ssh`（heredoc）/`lts_ssh_run`（单行）**，不要直接写 `"${SSH[@]}"`；本地命令用 `run_log`。
- 双份持续落盘：远端 `$RLOG_DIR/<日志名>.log` 与本机 `logs/<日志名>.log` 都是追加写、边执行边写；SSH 断开后远端日志仍保留，可重新登录查看。
- 说明里不要出现密码、license、仓库令牌；长任务（下载/解压/playbook）仍用远端 `setsid nohup` + 轮询 `log_line POLL`。
- 阶段结束写 `log_line SUMMARY "<一句话结论，含通过/失败项数量>"`；失败写 `log_line FAIL "<阶段>: <一行原因>（logs/<文件>.log）"`。

## 一、基础环境验收

```bash
lts_ssh 90-verify "基础环境验收" <<'REMOTE'
set -uo pipefail
echo "== nodes =="; kubectl get node -o wide
echo "== not-ready =="; kubectl get node --no-headers | awk '$2!="Ready"{print}'
echo "== system pods =="; kubectl get pods -A | egrep -v 'Running|Completed|NAME' || true
echo "== namespaces =="; kubectl get ns | egrep 'gitee|istio-system|tekton|ide|nfs|monitor' || true
echo "== istio =="; kubectl get pods -n istio-system 2>/dev/null || echo "NO istio-system"
echo "== storage =="; kubectl get sc
echo "== registry =="; systemctl is-active docker-registry.service 2>/dev/null
echo "== chartmuseum =="; kubectl get pods -A | grep -i chartmuseum || true
echo "== ansible container =="; nerdctl ps -a --format '{{.Names}}\t{{.Status}}' | grep ansible_deploy || echo "NO ansible_deploy"
REMOTE
```

判定：

| 项 | 通过条件 |
|---|---|
| 节点 | 所有节点 `STATUS=Ready` |
| 系统 Pod | `kube-system`、`local-path-storage`、`monitor`、`nfs` 下无 `CrashLoopBackOff`/`ImagePullBackOff`/`Pending`（长期 `Completed` 的 Job 除外） |
| istio（可选） | 仅在启用 VirtualService / 客户要求 Istio 入口时要求 `istio-system` 内 `istiod` 与网关 Pod `Running`；nginx 网关部署不依赖 istio，缺失不算失败 |
| StorageClass | 至少 `managed-nfs-storage`、`local-path` 可用（与 `deploy-config.yml` 的 `STORAGECLASS` 对应） |
| registry | `docker-registry.service` active |
| ansible 容器 | `ansible_deploy` 为 `Up` |

## 二、应用验收

```bash
NS="<namespace>"
lts_ssh 90-verify "应用验收" <<REMOTE
set -uo pipefail
echo "== helm releases =="; helm list -n "$NS"
echo "== pods =="; kubectl get pods -n "$NS" -o wide
echo "== abnormal =="; kubectl -n "$NS" get pods | egrep -v 'Running|Completed|NAME' || true
echo "== jobs =="; kubectl -n "$NS" get jobs
echo "== events (warn) =="; kubectl -n "$NS" get events --sort-by=.lastTimestamp | tail -30
REMOTE
```

判定口径：

- `Running` 且 `READY` 全部就绪（`n/n`）才算成功；`Completed` 只对 Job/初始化任务算成功。
- 允许短暂 `Init:0/1`、`PodInitializing`、`ContainerCreating`；超过 10 分钟仍未就绪按异常处理。
- 有 `CrashLoopBackOff`、`ImagePullBackOff`、`ErrImagePull`、`OOMKilled`、`Evicted`、`Pending`（因资源/亲和性）时，收集证据：

```bash
kubectl -n "$NS" describe pod <pod> | tail -40
kubectl -n "$NS" logs <pod> --tail=80 [--previous]
kubectl -n "$NS" get events --field-selector involvedObject.name=<pod>
```

- tekton 命名空间（`pipe_tekton_externel=false` 时通常为 `tekton`）与 `ide`（cloudide）要单独检查。
- Helm release `STATUS` 必须是 `deployed`；`failed`/`pending-upgrade` 时先 `helm history` 看失败版本。

## 三、访问入口验收

1. 网关 Service / Pod：

```bash
kubectl get svc -n <ns> | egrep 'gateway|LoadBalancer|NodePort'
kubectl get pods -n <ns> | egrep 'gateway'
```

2. 域名解析（有域名时）：在集群内 Pod 里解析，而不是只在宿主机：

```bash
kubectl -n "$NS" run dns-check-$RANDOM --rm -it --restart=Never --image=busybox:1.36 -- \
  sh -c "nslookup <domain> || cat /etc/resolv.conf"
```

离线环境没有 `busybox` 镜像时，改用集群里已有的镜像（如 `registry.k8s.io/pause` 或业务镜像）执行同一个 `nslookup`，或直接在任意业务 Pod 里 `cat /etc/resolv.conf` + `getent hosts <domain>`。

解析不到时按 gitee-ansible README 往 CoreDNS 加 hosts 记录（`kubectl -n kube-system edit cm coredns` + `rollout restart deploy coredns`），改前先备份 configmap。

3. HTTP 探活：

```bash
curl -sS -o /dev/null -w '%{http_code}\n' -H "Host: <domain>" http://<ingress-ip>/
curl -k -sS -o /dev/null -w '%{http_code}\n' https://<domain>/
```

预期 200/301/302；401/403 也说明网关通了但鉴权生效，需要在报告里区分。`502/503/504` 表示后端未就绪。

4. 可选：接口自动化（`plan.apiAutotest=true` 时）

```bash
nerdctl exec -w /data/gitee-ansible -i ansible_deploy /bin/sh -c \
  "ansible-playbook gitee-api-autotest.yml -e namespace=<ns> -e host=<domain> -e execProduct=<app1,app2>"
```

前提：license 已注册激活，否则会批量报"空间数量已超出限制"；耗时约 40 分钟，跑之前先向用户确认。

## 四、报告

写 `./.lts-deploy/<run-id>/report.md`，结构固定：

```markdown
# LTS 环境部署报告

- 运行 ID：<run-id>
- 部署类型：在线 / 离线
- 目标服务器：<masterIp>（节点：...）
- 域名：<domain>　命名空间：<namespace>
- 开始/结束时间：

## 基础环境
| 项 | 结果 | 证据 |
|---|---|---|
| 节点 Ready | ✅ 3/3 | kubectl get node |
| 系统 Pod | ✅ | 0 异常 |
| 网关 | ✅ | gitee-access-gateway Running |
| registry/chartmuseum | ✅ | ... |

## 应用
| 应用 | 结果 | Pod | Helm release | 备注 |
|---|---|---|---|---|
| gitee-one | ✅ | 6/6 Running | deployed | |
| gitee-code | ⏭️ 跳过 | — | — | 用户未选择 |

## 访问入口
| 入口 | 结果 | 说明 |
|---|---|---|
| http://<domain>/ | ✅ 302 | 跳转登录页 |

## 接口自动化
（由 lts-deploy-autotest 填写：覆盖产品、Job 结果、用例统计、报告页地址、归档文件路径；未执行时写明原因）

## 未完成项与风险
- ...

## 下一步建议
- ...

## 日志
- 时间线：./.lts-deploy/<run-id>/deploy.log
- 分阶段输出：./.lts-deploy/<run-id>/logs/
- 远端原始日志：/data/lts-deploy/logs/<run-id>/、/data/one-ansible/log/ansible.log、/data/gitee-ansible/log/ansible.log
```

同时把 `state.json` 的 `stage` 置为 `verified`（有失败项时置为 `failed` 并在报告里列明）。

最后向用户用表格汇报（应用 → 状态 → 访问地址），并明确"有失败项"而不是笼统说成功。

收尾写时间线：

```bash
log_line SUMMARY "verified：应用 <n> 个成功 / <m> 跳过 / <k> 失败；入口 <domain> <http_code>"
log_line NOTE "完整日志：$RUN/logs/（时间线：$RUN/deploy.log）"
```

## 五、常见失败对照

| 现象 | 常见原因 | 下一步 |
|---|---|---|
| Pod `ImagePullBackOff` | 离线镜像未导入本地 registry、`runtime_registry` 配错、imagePullSecret 缺失 | 检查 `/data` 镜像目录与 registry，确认 `deploy-config.yml` 的 `runtime_registry`；离线时重跑镜像导入与 `systemctl restart docker-registry` |
| Pod `Pending` | StorageClass 不存在/不匹配、节点资源不足、nodeSelector 打不到 | `kubectl describe pod` 看 events；核对 `STORAGECLASS`、节点标签与污点 |
| `CrashLoopBackOff` | 依赖的中间件/数据库未就绪、配置缺 key | 看 `logs --previous`；确认 `middleware-variable.yml` 与 endpoints |
| Helm `failed` | chart 版本/values 渲染失败 | `helm history` + `helm get values`，修正后重跑对应 playbook（playbook 幂等） |
| 网关 502 | 后端 svc 未就绪或 VirtualService 目标错 | 查 `kubectl get vs -n <ns>`、后端 pod |
| 域名解析失败 | CoreDNS 未加 hosts、域名未备案/未解析 | 按上文 CoreDNS 步骤处理 |
