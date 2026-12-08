---
name: "lts-deploy-autotest"
description: "部署后接口自动化测试与归档技能。每次 gitee-ansible 应用部署完成后默认自动执行；负责按本次实际部署的产品生成 execProduct、运行 gitee-api-autotest playbook、等待 api-test Job 结束、抓取 Job 日志、定位并访问 HTML 报告页面，最后把报告与日志归档到运行目录。"
compatibility: "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
metadata:
  version: "1.1.0"
  homepage: "https://github.com/kwaisu/lts-deploy"
  tags: "deployment,ansible,gitee,lts"
---

# 接口自动化（gitee-api-autotest）与结果归档

触发时机：`apps-ready` 之后自动执行（`plan.apiAutotest=false` 时跳过并在报告里写明原因）。也可以在用户单独要求"跑一遍接口自动化"时调用。

## 日志（本阶段必须写）

```bash
export RUN="$PWD/.lts-deploy/<run-id>"; export RUN_ID="<run-id>"
export RLOG_DIR="/data/lts-deploy/logs/$RUN_ID"
mkdir -p "$RUN/logs" "$RUN/autotest"
log_line() { printf '[%s] %-7s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$1" "$2" >> "$RUN/deploy.log"; }
run_log() { local s=$1 desc=$2; shift 3; log_line START "$desc"; "$@" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"; local rc=${PIPESTATUS[0]}; log_line END "rc=$rc $desc"; return $rc; }
lts_ssh() { local s=$1 desc=$2
  log_line START "$desc"
  "${SSH[@]}" "mkdir -p '$RLOG_DIR'; bash -c 'set -o pipefail; bash -s 2>&1 | tee -a \"$RLOG_DIR/$s.log\" \"$RLOG_DIR/session.log\"'" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"
  local rc=${PIPESTATUS[0]}; log_line END "rc=$rc $desc"; return $rc; }
lts_ssh_run() { local s=$1 desc=$2; shift 2
  log_line START "$desc"
  printf '%s\n' "$*" | "${SSH[@]}" "mkdir -p '$RLOG_DIR'; bash -c 'set -o pipefail; bash -s 2>&1 | tee -a \"$RLOG_DIR/$s.log\" \"$RLOG_DIR/session.log\"'" 2>&1 | tee -a "$RUN/logs/$s.log" "$RUN/output.log"
  local rc=${PIPESTATUS[1]}; log_line END "rc=$rc $desc"; return $rc; }
```

本阶段日志名：`50-autotest.log`（执行/轮询）、`51-autotest-collect.log`（抓日志/报告）、`52-autotest-archive.log`（归档）。归档目录 `./.lts-deploy/<run-id>/autotest/<timestamp>/`，打包为 `./.lts-deploy/<run-id>/autotest-<timestamp>.tar.gz`。

## 一、前置条件（缺一不可，缺了就停下问用户）

| 条件 | 为什么 | 检查方式 |
|---|---|---|
| 应用部署已完成（`state.stage = apps-ready`） | 测试的是刚部署的产品 | 读 `state.json` |
| **license 已注册并激活** | 未激活会报「空间数量已超出限制」，全量用例批量失败 | 让用户确认；不确定就先问，不要先跑再说 |
| 测试期间无人切换租户、无人中止任务 | README 明确禁止，会产生脏数据 | 告知用户本次测试期间不要操作页面 |
| 用户确认跑测试 | 全量约 40 分钟（team 约 15 分钟），会占用集群资源 | 展示 execProduct 与预计耗时后执行；生产环境额外确认 |
| 没有其它部署/升级在跑 | 避免互相干扰 | 不要和应用部署并行 |

## 二、生成 execProduct：只包含本次真正部署了的产品

从 `plan.json` 的 `appsResolved` 推导，**不要写死"全产品"**，否则没部署的产品会失败。

| 部署应用 | 计入 execProduct |
|---|---|
| one（底座） | `one` |
| code / team / pipe / scan / insight / wiki / repo / opera / gid | 同名 |
| cloudide | `ide` |
| jobcenter / jobcenter-tekton / file-server / gid-demo-init | 不单独计入（随 pipe/gid 覆盖） |
| ops / sense / backup / sca / certificate-management | 不支持，跳过并说明 |

```bash
NS=<namespace>; DOMAIN=<domain>
PRODUCTS=one
for app in <appsResolved 展开成空格分隔>; do
  case "$app" in
    one|code|team|pipe|scan|insight|wiki|repo|opera|gid) PRODUCTS="$PRODUCTS,$app" ;;
    cloudide) PRODUCTS="$PRODUCTS,ide" ;;
    one) ;;
    *) log_line NOTE "api-autotest 不支持 $app，已跳过" ;;
  esac
done
PRODUCTS=$(printf '%s' "$PRODUCTS" | tr ',' '\n' | awk '!seen[$0]++' | paste -sd, -)
log_line NOTE "execProduct=$PRODUCTS"
```

`gitee-api-autotest` 的 values 里还会取 `dataInit.username/password`、`deploy_language`、`https_enabled`、`domain_port`、`oneApiFlag`；这些沿用部署时的配置，不要临时改。

## 三、让结果页面可以从外部访问

`gitee-api-autotest` 的报告页由同命名空间下的 nginx 服务提供。`deploy-config.yml` 里 `nodeport_enabled: false` 时它是 ClusterIP，集群外打不开。执行前先打开 NodePort（默认端口 32500）：

```bash
lts_ssh_run 50-autotest "开启报告页 NodePort" \
  "cd /data/gitee-ansible && sed -i 's@^nodeport_enabled:.*@nodeport_enabled: true@' group_vars/all/deploy-config.yml && grep -n '^nodeport_enabled' group_vars/all/deploy-config.yml"
```

## 四、执行 playbook

```bash
lts_ssh_run 50-autotest "执行接口自动化 playbook（execProduct=$PRODUCTS）" \
  "nerdctl exec -w /data/gitee-ansible -i ansible_deploy /bin/sh -c 'ansible-playbook gitee-api-autotest.yml -e namespace=$NS -e host=$DOMAIN -e execProduct=$PRODUCTS'"
```

- 返回值非 0 或日志里 `failed` 不为 0：说明 autotest 没起来，先按 `lts-deploy-apps` 的排障处理，不要继续等 Job。
- 成功后集群里会出现 `api-test` 相关 Job/Pod（以及常驻的 nginx 报告 Pod），测试在 Job 内继续跑，**playbook 返回不等于测试完成**。

```bash
lts_ssh_run 50-autotest "查看 api-test 资源" \
  "kubectl -n $NS get jobs | grep -iE 'api-test|api-autotest|autotest'; kubectl -n $NS get pods | grep -iE 'api-test|api-autotest|autotest'"
```

## 五、等待执行完毕

每 60 秒轮询一次（不要用几秒一次的密集轮询）：

```bash
lts_ssh_run 50-autotest "轮询 api-test 进度" \
  "kubectl -n $NS get pods | grep -iE 'api-test|api-autotest|autotest'; kubectl -n $NS get jobs 2>/dev/null | grep -iE 'api-test|api-autotest|autotest'"
```

判定（按优先级）：

1. **完成**：Job 的 `COMPLETIONS` 显示 `1/1`，或测试 Pod 状态为 `Completed`/`Succeeded`；nginx 报告 Pod 保持 `Running` 属正常。
2. **失败**：测试 Pod 为 `Failed`，或 Job 的 `failed` 计数 > 0。失败也要继续抓日志和归档，报告里写清失败。
3. **进行中**：测试 Pod `Running`，继续等；全量约 40 分钟、team 约 15 分钟。
4. **超时**：超过 90 分钟仍未完成 → 不要 `kubectl delete` 或重跑（README 禁止中途停止/重跑，会留脏数据），向用户报告现状并等待人工决定。

轮询时同步一行到时间线：

```bash
log_line POLL "api-test：$("${SSH[@]}" "kubectl -n $NS get pods | grep -iE 'api-test|api-autotest|autotest' | awk '{print \$1\" \"\$3}' | tr '\n' ';'" 2>/dev/null)"
```

## 六、抓取 Job 日志

```bash
lts_ssh_run 51-autotest-collect "抓取 api-test Job 日志" \
  "POD=\$(kubectl -n $NS get pods -o name | grep -iE 'api-test|api-autotest|autotest' | grep -v nginx | head -1 | cut -d/ -f2); echo POD=\$POD; \
   kubectl -n $NS logs \"\$POD\" --all-containers=true --prefix=true --tail=1000"
```

- 日志会同时落到远端 `$RLOG_DIR/51-autotest-collect.log` 与本机 `logs/51-autotest-collect.log`。
- 日志只是参考，**实际结果以汇总日志和 HTML 报告为准**（README 明确说明）。

## 七、定位并访问自动化测试结果页面

### 7.1 从日志里找报告位置

```bash
lts_ssh_run 51-autotest-collect "定位 HTML 报告" \
  "POD=\$(kubectl -n $NS get pods -o name | grep -iE 'api-test|api-autotest|autotest' | grep -v nginx | head -1 | cut -d/ -f2); \
   kubectl -n $NS logs \"\$POD\" --tail=1000 | grep -iE 'report|html|报告|路径|地址|location|index' | tail -30"
```

README 只承诺"html 报告存储位置详见 api-test Job 日志"：以日志打印的实际路径为准，不要凭猜。

### 7.2 打开报告页

```bash
lts_ssh_run 51-autotest-collect "查看报告页服务与端口" \
  "kubectl -n $NS get svc -o custom-columns=NAME:.metadata.name,TYPE:.spec.type,NODEPORT:.spec.ports[*].nodePort,PORT:.spec.ports[*].port | grep -iE 'api-test|api-autotest|autotest'"
```

- `NodePort`（默认 32500）：访问 `http://<master-ip>:32500/`（若服务是别的 NodePort，以实际端口为准）。
- `ClusterIP`：在目标服务器上开端口转发，再访问同一个地址：

```bash
lts_ssh_run 51-autotest-collect "为报告页开端口转发" \
  "kubectl -n $NS port-forward --address 0.0.0.0 svc/<报告svc> 32500:80 >/dev/null 2>&1 & sleep 1; curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:32500/"
```

把"报告页地址 + 是否能打开（HTTP 码）"写进报告。打不开时先查 `kubectl -n $NS get pods | grep nginx`、`kubectl -n $NS describe svc <svc>`、本机防火墙。

## 八、归档自动化测试结果

归档目录固定：本机 `./.lts-deploy/<run-id>/autotest/<timestamp>/`，远端 `/data/lts-deploy/autotest/<timestamp>/`。归档内容必须包含：**Job 日志、HTML 报告、结果摘要、测试元信息**。

### 8.1 远端落盘

```bash
TS=$(date '+%Y%m%d-%H%M%S')
lts_ssh_run 52-autotest-archive "远端归档 Job 日志" \
  "mkdir -p /data/lts-deploy/autotest/$TS && POD=\$(kubectl -n $NS get pods -o name | grep -iE 'api-test|api-autotest|autotest' | grep -v nginx | head -1 | cut -d/ -f2); \
   kubectl -n $NS logs \"\$POD\" --all-containers=true --prefix=true > /data/lts-deploy/autotest/$TS/job.log 2>&1; \
   kubectl -n $NS get job -o yaml 2>/dev/null | grep -A5 -i 'name:.*api-test' > /data/lts-deploy/autotest/$TS/job.txt; \
   ls -l /data/lts-deploy/autotest/$TS"
```

### 8.2 拉取 HTML 报告

按第七步日志里打印的路径，把报告目录拉到远端归档目录（`kubectl cp` 需要容器内有 `tar`；没有就退化为 `kubectl exec cat` 逐文件）：

```bash
lts_ssh_run 52-autotest-archive "拉取 HTML 报告" \
  "kubectl -n $NS cp <测试Pod>:<报告目录> /data/lts-deploy/autotest/$TS/report"
lts_ssh_run 52-autotest-archive "报告文件清单" \
  "find /data/lts-deploy/autotest/$TS/report -maxdepth 2 -type f | head -20"
```

### 8.3 写结果摘要与元信息

```bash
cat > "$RUN/autotest/$TS/meta.json" <<EOF
{ "runId": "<run-id>", "namespace": "$NS", "domain": "$DOMAIN",
  "execProduct": "$PRODUCTS", "jobStatus": "<Succeeded|Failed|Timeout>",
  "reportUrl": "http://<master-ip>:32500/", "startedAt": "...", "finishedAt": "..." }
EOF
```

从 HTML 报告首页或汇总日志里提取通过/失败用例数，写进 `$RUN/autotest/$TS/summary.md`；提取不到就明确写"未提取，以 HTML 报告为准"，**不要编造数字**。

### 8.4 本地归档与打包

```bash
lts_ssh_run 52-autotest-archive "远端打包归档" \
  "tar czf /data/lts-deploy/autotest-$TS.tar.gz -C /data/lts-deploy/autotest/$TS . && ls -lh /data/lts-deploy/autotest-$TS.tar.gz"

run_log 52-autotest-archive "拉回归档到本机" -- \
  "${SSH[@]}" "cat /data/lts-deploy/autotest-$TS.tar.gz" > "$RUN/autotest-$TS.tar.gz"
```

同时把归档清单记进时间线：`log_line SUMMARY "autotest：execProduct=$PRODUCTS，结果=<Succeeded|Failed>，归档=$RUN/autotest-$TS.tar.gz"`。

## 九、回写状态与报告

1. `state.json` 的 `stage` 置为 `autotest-done`（失败也归档，但 `stage` 记 `failed` 并在报告写明）。
2. `report.md` 增加「接口自动化」一节：

```markdown
## 接口自动化
| 项 | 内容 |
|---|---|
| 覆盖产品 | one,code,scan,... |
| Job 结果 | Succeeded / Failed / Timeout |
| 用例统计 | 通过 x / 失败 y（或"以 HTML 报告为准"） |
| 报告页 | http://<master-ip>:32500/ |
| 归档 | ./.lts-deploy/<run-id>/autotest-<timestamp>.tar.gz |
| Job 日志 | ./.lts-deploy/<run-id>/autotest/<timestamp>/job.log |
```

3. 向用户汇报：覆盖产品、Job 结果、报告页地址、归档文件路径。

## 十、常见失败

| 现象 | 处理 |
|---|---|
| 日志大量"空间数量已超出限制" | license 未激活；停止跑测试，让用户先注册 license，再重跑 autotest（不要改业务配置绕过） |
| playbook 报 `Failed to find chart` / 拉镜像失败 | 离线制品没生效：回 `lts-deploy-offline` 第三节或检查 registry/chartmuseum |
| api-test Pod `Pending` | PVC/StorageClass 或节点资源不足；`describe pod` 看 events |
| Job 超过 90 分钟未完 | 不删除、不重跑；先报告并等用户指示 |
| 日志里找不到报告路径 | 用 `kubectl -n $NS logs <pod> | tail -200` 看尾部；`kubectl -n $NS exec <pod> -- sh -c 'ls /'` 找挂载目录，再按实际路径归档 |
| 报告页 502/打不开 | 确认 NodePort/端口转发、nginx Pod Running、`nodeport_enabled=true` 已生效（svc TYPE 是否已变） |
| 测试期间用户切了租户 | 结果可能脏；在报告里明确标注"测试期间有租户切换，结果可能不可信" |
