# agent-permission-kit

[English](README.md) | 简体中文

仓库：[agent-permission-kit](https://github.com/csl1997/agent-permission-kit)

目标：让 AI 编程 Agent 少问权限，同时不牺牲安全。这是设计目标，不是保证。

## 问题

日常任务（如读文件、改代码、运行测试）频繁请求审批，会打断工作，也让删除真实工作成果、推送到远程、发送消息或花钱等高风险请求容易被忽略。

## 工作原理

本工具包由一份与平台无关的策略（[policy/POLICY.md](policy/POLICY.md)）、一份描述性的用户配置和一段供 Agent 遵守的规则块组成。

- **普通工作默认允许。** 在工作区根目录内，Agent 可以读、写、构建、测试，并删除符合条件的临时文件（匹配用户临时文件 `glob`，或可证明是本任务中由它新建的文件）。
- **危险类别按模式把关。** 内置类别为 `delete_non_temp`、`git_push`、`external_message` 和 `payment`；你可以用 `matchers` 添加自定义类别。
- **固定优先级，按效果逐一判定。** 依次是仅限人类修改的设置、`always_deny`、`always_allow`、模式，然后才是已采纳的学习规则和基线。一个操作的每个效果分别判定，最严格的结果胜出。
- **范围检查相互独立。** 即使 `always_allow` 或 `full` 已允许同一操作的危险效果，工作区外的路径或连接未列出的主机仍可能需要询问（`ask`）。
- **学习只给建议。** 默认关闭，只提出由你自己采纳的窄规则，且绝不建议覆盖策略的 `deny` 结果或用户的拒绝。
- **超时即拒绝。** 审批窗口到期仍未获回应时，结果为超时，视为拒绝。
- **Agent 不能修改自己的权限。** 只有你能修改设置、规则文件和平台权限；Agent 只能起草提案。

## 模式

模式只适用于仍由模式把关的危险效果。

| 模式 | 要求 |
| --- | --- |
| `strict` | 每个操作需要两次措辞不同的直接确认：第一次确认意图，第二次确认 Agent 复述的确切目标和影响。 |
| `normal` | 每个操作一次直接确认。当原生提示显示了足够上下文且与批准范围一致时，你在原生审批中的点击也算数。 |
| `full` | 不再需要额外的模式确认。用户名单、范围检查、原生提示及其他检查仍然适用。 |

当用户的 `always_allow` 匹配对某个危险效果胜出时，它只免去 Agent 原本会额外请求的模式确认，不会绕过平台的原生提示；如果平台仍会询问，由你来回答那个提示。

## 快速开始

手动设置，共三步。TOML 文件是供你和 Agent 参考的描述性配置，平台不会自动加载或执行它。

1. 将 [templates/agent-permission.example.toml](templates/agent-permission.example.toml) 复制为你自己的 `agent-permission.toml` 并编辑：工作区根目录（例如 `~/project`）、模式以及允许和拒绝名单。
2. 将[规则块](templates/rule_block.md)粘贴到你项目自己的 Agent 指令文件（如 `AGENTS.md` 或 `CLAUDE.md`）中，并告诉 Agent 你的 `agent-permission.toml` 在哪里。这些文件名指的是你自己项目中的文件，不是本工具包的内容。
3. 另行自己设置 Agent 平台实际的权限和沙箱。在 `strict` 和 `normal` 下，按策略默认保留危险效果的原生审批。本工具包不提供适配器，也不会自动修改任何东西。

## 状态 / 路线图

当前已有：核心策略、模板和自检。

计划中：

- Codex、Hermes Agent 和 Claude Code 的适配示例。
- 一条命令的安装器：默认只预览改动，只有加 `--apply` 才写入。
- 可复用的 skill。

## 局限

- 规则文本和 skill 是软性护栏，不是操作系统级安全边界。
- `strict` 的双重确认依赖 Agent 遵守规则文本。
- 不保证零确认。
- 授予写权限的文件沙箱无法区分正常编辑和恶意删除。

详见[威胁模型](docs/threat_model.md)。

## 自检

需要 Python 3.11 或更高版本；检查只使用标准库，无需第三方包。在仓库根目录运行：

```sh
python3 tests/check_public_files.py
python3 -m unittest tests/check_public_files_test.py
```

这些检查针对公开文档和示例配置（隐私扫描、模板结构和必需措辞），不测试运行时执行。

## 许可证

[MIT](LICENSE)
