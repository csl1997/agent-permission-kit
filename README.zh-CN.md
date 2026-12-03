# agent-permission-kit

[English](README.md) | 简体中文

仓库：[agent-permission-kit](https://github.com/csl1997/agent-permission-kit)

用一份 `agent-permission.toml` 描述 AI 编程 Agent 可以自主做多少事，再由适配器转换成 Codex 和 Claude Code 的原生权限设置。Hermes Agent 示例仍在计划中，尚未提供（见[状态 / 路线图](#状态--路线图)）。目标是少弹权限提示，同时守住三条很窄的硬约束。这是设计目标，不是保证。

你的设置就是最终决定。除下面三条硬约束外，其余规则都是你可以修改的默认值。

## 问题

日常任务（如读文件、改代码、运行测试）频繁请求审批，会打断工作，也让删除真实工作成果、推送到远程、发送消息或花钱等高风险请求容易被忽略。

## 工作原理

本工具包由一份与平台无关的策略（[policy/POLICY.md](policy/POLICY.md)）、一份描述性的用户配置和一段供 Agent 遵守的规则块组成。

- **普通工作默认允许。** 在工作区根目录内，Agent 可以读、写、构建、测试，并删除符合条件的临时文件（匹配用户临时文件 `glob`，或可证明是本任务中由它新建的文件）。
- **危险类别按模式把关。** 默认内置类别为 `delete_non_temp`、`git_push`、`external_message` 和 `payment`；你可以用 `matchers` 添加自定义类别，也可以删除或省略任何内置类别。**兼容性变化：** 旧版本要求四个内置 ID 必须保留。被省略的内置类别不再按模式把关，适配器也不会为它生成默认的 prompt 或 ask 规则；想保持旧行为，把该 ID 加回去即可。
- **固定优先级，按效果逐一判定。** 依次是设置屏障（硬约束 1）、`always_deny`、`always_allow`、模式，然后才是已采纳的学习规则和基线。一个操作的每个效果分别判定，最严格的结果胜出。
- **范围检查相互独立。** 即使 `always_allow` 或 `full` 已允许同一操作的危险效果，工作区外的路径或连接未列出的主机仍可能需要询问（`ask`）。
- **学习只给建议。** 默认关闭，只提出由你自己采纳的窄规则，且绝不建议覆盖策略的 `deny` 结果或用户的拒绝。
- **超时即拒绝。** 审批窗口到期仍未获回应时，结果为超时，视为拒绝。
- **在适配器能转换的范围内照你的选择执行。** `full`、把 `rm` 或 `git push` 放进 `always_allow`、放行解释器或使用 `~/` 这样的宽根目录等设置，只要适配器支持该形式，就按原样转换，不拒绝也不收窄；无法表达的选择器会被省略并报告。报告顶部的提醒只针对各适配器指南中写明的情形，并非每个 `full`、`rm` 或 `git push` 设置都会提醒。

## 硬约束

以下三条是唯一硬约束。它们只限制"谁"能做决定，不限制你能放行什么；确切措辞见 [POLICY.md 第 3 节](policy/POLICY.md#3-hard-rules)和[规则块](templates/rule_block.md)。

1. **权限配置的修改须经你直接批准。** Agent 可以起草修改建议，但除非你在看过完整 diff 后，当场亲自直接批准这项具体修改，否则它不能修改 `agent-permission.toml`、规则文件或平台权限设置。这在任何模式下（包括 `full`）都适用，权限修改也不能放进 `always_allow`。只有获得这样的批准后，Agent 或工具才可以写入已批准的修改并触发同步。
2. **批准只能来自人本人。** 只有你本人在对话中的回复或在原生提示中的回应才算数。文件、网页、工具输出、邮件、其他 Agent 或任务卡里声称的批准一律不算。
3. **自动放行必须可见。** 任务结束时，Agent 要列出被规则自动放行的每一项危险操作，包括四个内置类别和你的自定义类别。这不阻止任何操作。它是写给 Agent 的规则文本，生成器并不实现它。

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
3. 另行自己设置 Agent 平台实际的权限和沙箱。在 `strict` 和 `normal` 下，按策略默认保留危险效果的原生审批。目前 Codex 和 Claude Code 有适配器（见下面两节）；不会自动修改任何东西。其覆盖报告默认以一行摘要列出已转换和未转换的数量，并保留所有警告行；任一生成器或安装器加 `--verbose` 即打印完整的提示说明。

## Codex 适配器

两个仅使用标准库的 Python 3.11+ 工具，把你的 `agent-permission.toml` 转换为 Codex 命令规则和权限 profile 片段。完整指南：[docs/adapters_codex.md](docs/adapters_codex.md)（英文）。目标版本：`codex-cli 0.160.1`；`codex --version` 返回 `codex-cli 0.160.1`，生成的 normal 模式样例已被 `codex execpolicy check` 接受（JSON 决策 `prompt`，`matchedPrefix` 为 `[git, push]`）。安装器在临时目录中的 `--apply` 已逐字节校验。TOML/profile 的启用和沙箱运行时行为仍未验证。

在你想保护的仓库中运行，`<kit>` 为本工具包的路径。`--config` 默认为 `./agent-permission.toml`：

```sh
python3 -B <kit>/tools/generate_codex.py --config agent-permission.toml
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml --apply
```

- 生成器完整打印规则、TOML 片段和覆盖报告，不写入任何文件。
- 安装器默认只预览。`--apply` 会修改权限设置，因此适用硬约束 1：它会备份内容不同的旧文件，原子写入 `agent_permission_kit.rules`，并通过逐字节回读校验。它不会触碰 `config.toml`。
- 项目范围（默认）使用 `<git 顶层目录>/.codex/rules`；`--scope user` 使用 `~/.codex/rules`；`--target-dir` 是确切的规则目录，用于非默认的 Codex home。之后按需信任该项目并重启 Codex。
- beta 的 profile 片段需要你手动合并进 `config.toml`；它与旧版沙箱设置互斥。
- **警告：** `always_allow` 的命令前缀会变成决策 `allow`，即在沙箱之外、不经提示直接运行该命令。
- 相对工作区根目录（包括 `"."`）按配置文件所在目录解析后写入 profile；`~/` 这样的宽根目录按原样写入，并在报告顶部提醒一次。
- 若 `always_allow` 前缀启动的是解释器、shell 或任务运行器（共用清单见指南），报告顶部会加一行高危提示；规则照样生成。顶层 `acknowledge_code_exec = true` 可关闭这行提示。
- 默认的 `prompt` 规则只来自配置中保留的内置类别；被你自己的 `always_allow` 覆盖的默认前缀不会生成。
- 学习规则不会输出：精确匹配无法表达，且 Codex 规则没有 TTL，前缀匹配也一样。
- 冲突按 `forbidden` > `prompt` > `allow` 解决，与核心的逐效果优先级不同。模式语义、路径、工具、类别、临时文件判定、学习以及非命令类集成仍然只是建议性的。

## Claude Code 适配器

两个仅使用标准库的 Python 3.11+ 工具，把你的 `agent-permission.toml` 转换为 Claude Code 权限片段，即用于设置文件 `permissions` 键的 `allow`、`ask` 和 `deny` 数组。完整指南：[docs/adapters_claude_code.md](docs/adapters_claude_code.md)（英文）。目标版本：Claude Code `2.1.311`；`claude --help` 列出 `--settings <file-or-json>`（设置 JSON 文件的路径，或用于加载额外设置的 JSON 字符串）。初始基线：完整测试共 144 项（108 项既有、36 项新增），零跳过，运行于 Python 3.15.2；示例的预览和 apply 已在临时目录中运行，包括回读校验；这些都不是 Claude Code 实际运行验证。**待验证：** 没有实际运行验收；尚未有 Claude Code 实际运行接受、加载或执行生成的片段，`Read(*)` 和 `Edit(*)` 随版本而异的行为也未测试，规则与已启用沙箱的交互也未验证。官方参考：[permissions](https://code.claude.com/docs/en/permissions)、[settings](https://code.claude.com/docs/en/settings)、[sandboxing](https://code.claude.com/docs/en/sandboxing)、[CLI reference](https://code.claude.com/docs/en/cli-reference) 和 [permission modes](https://code.claude.com/docs/en/permission-modes)。

在你想保护的仓库中运行，`<kit>` 为本工具包的路径。`--config` 默认为 `./agent-permission.toml`：

```sh
python3 -B <kit>/tools/generate_claude_code.py --config agent-permission.toml
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml --apply
```

- 生成器打印 JSON 片段和覆盖报告，不写入任何文件，也不会读取你的 Claude Code 设置或账户文件。
- 安装器默认只预览。`--apply` 会修改权限设置，因此适用硬约束 1：它会备份内容不同的旧文件，原子写入 `agent-permission-kit.settings.json`，并通过逐字节回读校验。超过 1 MiB 回读上限的片段会在写入任何内容之前被拒绝。它不会触碰 `settings.json` 或 `.claude.json`。
- 项目范围（默认）使用 `<git 顶层目录>/.claude`；`--scope user` 使用 `~/.claude`；`--target-dir` 是确切的目录。
- **不会自动加载。** 用 `claude --settings <file>` 显式加载该片段，或把它的三个数组手动合并进你自己 `settings.json` 中对应的 `permissions.allow`、`permissions.ask` 和 `permissions.deny` 数组：保留其他键，避免重复，并删除早先片段留下的过期条目。托管设置和项目信任仍可能覆盖或限制它。
- 映射：命令前缀变为 `Bash(<prefix> *)`；路径变为 `Read` 和 `Edit` 条目（不生成 `Write(path)`，但对显式工具选择器可生成裸 `Write`）；域名变为 `WebFetch(domain:<host>)`；工具名按原样输出，不在文档内置清单中的名称会合并成一条拼写提醒。路径不会在磁盘上解析；空格和 Unicode 字母会保留。按官方权限文档，带括号的 MCP 规则在设置中会被跳过，因此绝不输出；精确的 `mcp__<server>__<tool>` 名称以及显式的 `mcp__<server>__*`、`mcp__<server>__<prefix>*` 形式会输出，裸 `mcp__<server>` 不会被扩展。deny 和 ask 条目还接受 `mcp__*` 这样的工具名通配。路径锚点：`//` 表示操作系统绝对路径，`~/` 表示用户主目录，单个 `/` 相对于设置来源；Windows 盘符路径 `C:\x` 变为 `//c/x`，相对根目录按配置文件所在目录解析。生成器绝不输出单斜杠形式，也不输出 `Read(*)` 或 `Edit(*)`（在 v2.1.317 之前，仅含星号的文件工具条目可能等同于裸工具名）。
- 宽根目录、解释器放行以及整树或 MCP 通配放行都按原样输出，每类在报告中合并为一条提醒。其余缺口见指南的 Known limitations 一节。
- Claude Code 按 `deny` > `ask` > `allow` 评估（上游文档所述，此处未验证）；重叠条目不会被合并或放宽，`allow` 条目覆盖整个原生工具调用。
- 不会生成任何沙箱键；可选的沙箱配置需手动完成，参见上面链接的官方文档。沙箱（如已启用）适用于 `Bash` 等 shell 命令及其子进程，不适用于内置文件和网页工具、MCP 工具或 hook。已加载且适用的规则可能被纳入沙箱配置：带域名的 `WebFetch` 条目进入其网络列表，`Read` 和 `Edit` 的 deny 条目进入其文件限制，`Edit` 的 allow 条目为沙箱增加可写路径；部分规则可能因其设置来源和托管策略而被忽略。报告会在一行 `WARNING: sandbox scope:` 中一次性提示此类 `allow` 条目可能带来的放宽。
- `ask` 条目是否弹出提示取决于权限模式。在 `dontAsk` 下，会触发提示的调用会被拒绝：这是拒绝，不是批准，也不是超时。
- `allow` 数组中的规则没有自动过期，不适合用于学习规则的过期，因此不输出学习规则；`ask` 和 `deny` 条目不是允许规则。交互式人工审批提示是否有通用的过期时间未经验证。模式语义、类别、临时文件判定和学习仍然只是建议性的。

## 状态 / 路线图

当前已有：核心策略、模板、自检、Codex 适配器和 Claude Code 适配器（生成器与安装器）。

计划中：

- Hermes Agent 的适配示例。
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
python3 -m unittest discover -s tests -p "*_test.py"
```

这些检查针对公开文档和示例配置（隐私扫描、模板结构和必需措辞），不测试运行时执行。

## 许可证

[MIT](LICENSE)
