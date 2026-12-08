# LTS 环境部署 · Agent Skills 规范版

按 [Agent Skills 规范](https://agentskills.io/specification) 生成的技能集合：每个目录一个技能，`SKILL.md` 只保留规范允许的 frontmatter 字段（`name`、`description`、`compatibility`、`metadata`），不依赖任何宿主私有字段。

版本：1.1.0

## 技能

| 技能 | 说明 |
|---|---|
| `lts-deploy` | LTS 环境部署的主工作流（工作流入口）。当用户要求给客户环境部署 Gitee 产品、做 POC 环境搭建、在线/离线部… |
| `lts-deploy-apps` | gitee-ansible 应用产品部署技能。当基础环境已通过门禁、需要按用户选择的应用清单部署 Gitee 产品时加载… |
| `lts-deploy-autotest` | 部署后接口自动化测试与归档技能。每次 gitee-ansible 应用部署完成后默认自动执行；负责按本次实际部署的产品生… |
| `lts-deploy-base` | one-ansible 基础环境执行与门禁技能。当部署制品已就位（在线已 clone 仓库、离线已解压安装包）时加载；负… |
| `lts-deploy-host` | 目标服务器 SSH 接入与主机预检技能。当部署计划已生成、需要在目标环境执行任何命令之前加载；负责验证 SSH 登录、r… |
| `lts-deploy-inputs` | 部署参数收集与校验技能。当 lts-deploy 工作流开始、或用户要新建/修改一次环境部署计划时加载；负责按在线/离线… |
| `lts-deploy-offline` | 离线部署的制品准备与生效技能。当部署类型为 offline 时加载；负责在目标服务器下载并校验三个离线包（one-ans… |
| `lts-deploy-online` | 在线部署的制品准备技能。当部署类型为 online 时加载；负责在目标服务器上验证公网依赖、把 one-ansible … |
| `lts-deploy-verify` | 部署验收与报告技能。当基础环境或应用部署完成后加载；负责检查节点、命名空间内 Pod/Job 状态、Helm relea… |

## 使用

把需要的技能目录复制（或软链）到宿主的技能根目录，重启/新开会话即可：

```bash
# Claude Code（个人级）
cp -R lts-deploy* ~/.claude/skills/

# Claude Code（项目级）
mkdir -p <repo>/.claude/skills && cp -R lts-deploy* <repo>/.claude/skills/

# DeepSeek Harness / 其它兼容 Agent Skills 的宿主
cp -R lts-deploy* "${DSH_HOME:-$HOME/.dsh}/skills/"
```

入口技能是 `lts-deploy`（编排工作流），其余是阶段技能：inputs / host / online / offline / base / apps / autotest / verify。

## 单技能 zip

`dist/skill-zips/<技能名>.zip` 是每个技能单独的包，zip 根就是技能目录（`<技能名>/SKILL.md`），可直接上传到支持 Agent Skills 的平台，或：

```bash
unzip lts-deploy-apps.zip -d ~/.claude/skills/
```

## 校验

在仓库根目录执行：

```bash
python3 scripts/build_agent_skills.py --check   # 校验本目录
python3 scripts/build_agent_skills.py           # 源技能变更后重新生成
```

校验项：仅允许规范字段、`name` kebab-case 且 ≤64、`description` ≤1024、`compatibility` ≤500、`metadata` 为字符串映射、正文非空。
