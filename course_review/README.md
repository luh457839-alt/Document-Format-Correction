# 基于智能体的课程设计报告格式审查与修复系统

在仓库根目录运行。当前开发机已创建 .venv，Windows PowerShell 直接执行下面的命令。

~~~powershell
.\.venv\Scripts\python.exe -m course_review
~~~

浏览器打开 http://127.0.0.1:8765 。首页展示一份已保存的示例对照。打开右侧“审查设置”，上传 DOCX 或点击“使用此示例”载入原件，选择审查模式后点击“审查并修复”。服务默认采用风险分级。Ctrl+C 停止服务。旧版 launch_gui.bat 仍指向历史 Gradio 项目。

## 单文档工作台

- 左侧按大纲或同类修改定位，中央默认显示当前稿。绿色边线标识版本差异，黄色表示风险，红色表示待确认。按住 Shift 悬停查看原文，点击边线固定详情。可开关各类标记，用眼睛按钮切换纯净阅读，或在“对比”里选择历史基准。
- 载入原件后，左键定位或在同段拖选，右键及工具栏可调格式。Ctrl+Z、Ctrl+Y 撤销和重做，Ctrl+S 保存并验证。草稿只在当前标签页内存中维护，刷新或关闭会丢弃。审查前先保存或放弃草稿。正文文字保持只读。
- 在“专项审查”里选择范围并输入格式或结构问题，如“检查各级标题编号是否连续”。结果标在当前稿上。只核对明确条款和可提取的结构，缺少标准或证据时给出提示。
- 支持文件访问接口的浏览器可跟踪用户选择的本地文件。用 Word 保存后，网页提示载入更新。已保存的版本可在支持 Word 的 Windows 主机上使用“打印预览”，或在“导出”中生成 Word 修订副本。结构视图的字体和分页受浏览器影响。

使用密钥文件时预选线上模型。遇到账户或权限错误，可以选择本机规则重试。详见[单文档工作台验收记录](notes/单文档工作台验收.md)。

## 审批、纠正和回滚

| 模式 | 执行规则 |
| --- | --- |
| 风险分级 | 自动执行低风险项，中高风险项由用户批准。 |
| 事前审批 | 先看清单，按批准的操作生成结果。 |
| 事后审计 | 自动执行低中风险项，高风险项等待批准。 |
| 仅审查 | 生成建议和审计，返回原件。切换模式可复用分析。 |

1. 在“修改审计”按风险、状态或属性筛选。卡片列出原值、建议值、实际值、依据和依赖。批量选择作用于全部筛选页，按“应用选择并生成新版本”提交。某个角色被拒绝后，依赖它的子项即使已批准也会受限。无充分依据的角色与缺号在“人工复核”单独处理。
2. 可撤销一项属性或整段修改。需要纠正漏判时展开“正文与标题”，找到原段后指定角色或手动调整格式。所有未提交选择只存在于当前页面。已有编号与模板冲突时可选择保留原样。
3. 从“版本历史”打开任意已保存版本，继续审批或恢复。V0 对应原件；恢复操作追加版本，旧分支仍在。打开“只读审计”可查看对应版本、下载文档与导出 JSON。只读页面依赖本机服务和数据库。
4. 文档与模板原始字节、历次输出及审计保存在本机 output/course_review.sqlite3.versions.sqlite3，检查点在 output/course_review.sqlite3。两份数据库共同支持重启后续审。未设置自动清理。只读页面属于同一台机器上的查看入口。历史版本可离线续审，上传新文档时依当前配置执行。

详见 [风险审批与回滚实验](notes/审计回滚验收.md)、[版本管理](notes/版本管理.md) 和 [交互测试](notes/web.md)。

新版本支持上传 Word 格式模板。选择模板后可留空格式要求，也可逐项指定覆盖值。页面会列出用户要求与模板的差异。检查 [实测过程与样例](notes/模板闭环验收.md) 和 [新版标签规则](notes/标签版本.md)。历史开发集及人工复核记录的口径见 [旧版实验](notes/线上验收.md) 与 [助手暂评](notes/助手暂评.md)。

## 新环境安装

测试版本为 Windows、CPython 3.13.9。可用 uv 在根目录执行以下命令。Linux 激活脚本为 source .venv/bin/activate，也可以用 python -m venv 和 python -m pip install -r course_review/requirements.txt 安装。

~~~powershell
uv venv .venv --python 3.13
uv pip install -r course_review/requirements.lock
.\.venv\Scripts\Activate.ps1
python -m pytest course_review -q
python -m course_review --port 8765
~~~

## 输入与规范

支持单栏 Word Transitional .docx，报告和模板分别限制 20 MiB，解压上限 128 MiB。标题支持题名和 H1 至 H3，正文包括列表和段首强调。列表保留原编号关联、层级和缩进。局部强调默认保留，明确指定取消加粗时才按要求清除。表格、图片、代码、图表题注、公式及元数据可单独指定规则。目录、页眉页脚、复杂浮动对象等按结构边界保护。

> 一级标题三号黑体加粗居中，二级标题四号黑体左对齐，三级标题小四黑体加粗，正文小四宋体 1.5 倍行距首行缩进2字符段前0磅段后6磅

也可在学校模板基础上补充以下要求。

> 正文改为小四仿宋，行距1.5倍，一级标题居中，三级标题使用连续编号，图题五号宋体居中置于图下，表题五号黑体居中置于表上，公式居中且编号右对齐，图片居中最大宽度12厘米，表格居中小五宋体表头加粗，代码Consolas五号单倍行距

优先顺序为用户明确属性、模板文字说明、模板示例属性和系统默认值。模板模式中默认值补足标题及正文缺失的字段，单独提交指令时仅指定相应样式属性。缺号恢复要求有编号规则、可信标题和唯一的同级间隙。已有编号冲突、层级或对象关系不明时看待复核提示。部分完成可下载已校验稿，全部待确认或无需修改时可下载原件，结构、指纹或读回失败时仅返回诊断。

可用 COURSE_CHECKPOINT_DB 指定检查点位置，版本库随之移动到对应路径旁。切换文档、模板、要求或模型开关会启动新审查。续审从原件重新计算大纲依赖、更新变更计划并验证整个输出。把修复稿作为新文档复查时会重新调用已启用的线上模型。

离线支持常用中文字号、磅值、字体、加粗、对齐、段前后间距、首行缩进及倍数行距。模型模式通过 Pydantic 接收复杂表达，确定性解析完整匹配时优先使用本地结果。差异会展示在审计页面。模型仅接收规则和模糊候选的局部窗口。全文基线仅在评测命令显式加 --model 时调用。

## 模型接入

进入“审查设置 → 模型设置 → ＋ 新建”，选择 APIZN、DeepSeek、OpenAI 预设或手动填写 OpenAI 兼容 API 的基础地址。填写站点名称、API Key 或导入仅含一行密钥的 UTF-8 TXT 文件，点击“获取模型列表”，选择模型并点击“测试模型”。支持直接填写模型 ID。一次测试会用“正文小四宋体”核对模型实际返回的字体与字号。点击“保存站点并应用”后，当前工作台使用所选站点。已有站点可从下拉框切换、编辑或删除。

![新建模型站点](experiments/mode-check/新增站点.png)

- 基础地址以服务提供的 API 根路径为准，例如 https://ai.apizn.com/v1 。线上接口使用 HTTPS，本机 localhost、127.0.0.1 和 [::1] 可用 HTTP，密钥可留空。高级设置提供温度、请求超时以及 function_calling 和 json_schema 两种结构化返回方式。具体支持情况取决于服务。
- 页面新增的站点保存在检查点数据库旁的 .sites.sqlite3 中。Windows 使用当前用户的 DPAPI 加密保存密钥，其他系统仅在服务进程内保留密钥，重启后需重新填写。TXT 导入取文件当时的值。更换基础地址需要重新配置对应密钥。浏览器只记录站点 ID、模型名、默认模式和模型辅助开关。
- 新审查和专项审查使用所选配置。更改站点后可对当前稿发起新分析。打开历史版本继续审批时沿用已保存的分析与模型身份，删除站点后仍可从本机检查点继续审批。

### 启动配置

本机默认使用 APIZN 的 gpt-5.6-luna。需要服务启动时自动读取指定的密钥文件，可在仓库根目录执行以下命令。

~~~powershell
python -m course_review --apizn-key-file "$env:USERPROFILE\Desktop\key.txt" --model gpt-5.6-luna --save-model-config
~~~

服务将站点、模型名和密钥文件绝对路径保存在本机忽略目录 output/course_review.model.json，密钥内容始终由后端从指定文件载入。后续从同一目录运行 python -m course_review 可复用配置。添加 --offline 可单次使用本机规则。未配置时默认走本机规则。若使用 DeepSeek 官方密钥，改用 --deepseek-key-file 和该账户可用的模型名。站点参数互斥。

启动配置在站点列表里可供选择，服务地址和密钥文件由命令行管理。HTTP 401、402、403、404、429 分别提示凭据、余额、权限或额度、模型或接口、频率问题。实测见[四模式端到端验收](notes/四模式端到端验收.md)。

如需运行完整能力探针，另行执行以下命令。

~~~powershell
python -m course_review.model_check output/apizn-run1.json --apizn-key-file "$env:USERPROFILE\Desktop\key.txt" --model gpt-5.6-luna
~~~

能力探针分别记录 4 条规范的模型原始结果与最终采用值、8 个段落角色、合成报告的线上全流程与用量。退出码 0 表示完成调用和工作流，判断模型准确性还需核对 raw_exact 和 correct。每次运行使用新的结果文件名。接口失败时保留错误分类。历史 [人工复核与裁决](notes/人工复核.md) 使用 v1 标签。新版评测按生成器 v2 角色重新核对锚点，见 [标签版本](notes/标签版本.md)。

## 历史开发集复现实验

以下是上一阶段本机实验环境，模型来源和散列见开发实录。运行时文件位于本机忽略目录 .tmp。

~~~powershell
.\.tmp\model-host\node_modules\@cherrystudio\llama-server-win32-x64\llama-server.exe -m .tmp/qwen.gguf --host 127.0.0.1 --port 18276 -c 65536 --parallel 2 -ctk q8_0 -ctv q8_0 -ngl 99 --reasoning off --jinja --no-webui --log-disable
~~~

在另一个已激活虚拟环境的终端执行以下命令。

~~~powershell
$env:COURSE_MODEL = 'Qwen3-0.6B-Q8_0'
$env:COURSE_BASE_URL = 'http://127.0.0.1:18276/v1'
$env:COURSE_METHOD = 'json_schema'
python -m course_review
~~~

## 复现实验

~~~powershell
python -m course_review.benchmark generate .tmp/new-samples --count 5 --seed 42
python -m course_review.benchmark evaluate course_review/experiments/synthetic .tmp/recheck --model
python -m course_review.prepare_public .tmp/real1.docx .tmp/real2.docx .tmp/new-public
python -m course_review.benchmark evaluate .tmp/new-public .tmp/recheck-public --model
~~~

省略 --model 可测试离线组。使用空输出目录，避免覆盖此前证据。新增规范报告可用 inject 命令生成变异体，新增真实报告可用 labels 命令生成标注草稿。命令参数和六项指标定义见 [评测设计](notes/benchmark.md)。

- [开发实录](notes/开发实录.md) 记录归档、环境、调试、模型和回归。
- [感知](notes/perception.md)、[写回](notes/writer.md) 和 [交互](notes/web.md) 记录模块设计与测试边界。
- [实验报告](notes/实验报告.md) 包含公开来源、标签约定、结果和局限性。
- [模型合成集](experiments/final-synthetic/summary.json)、[模型公开正文集](experiments/final-public/summary.json)、[离线合成集](experiments/final-offline/summary.json) 各自目录内有逐文档 evidence.jsonl 和六项指标图 metrics.png。

## 结果解释

通过校验表示目标包结构、允许变化之外的指纹和已执行的属性规则均通过。标为复核的编号问题仍需确认。检查依据为 OOXML 和有效属性，未模拟 Word 全部排版、字体替代和分页行为。表格内已有结构错误也可能触发回滚。无损统计仅适用于实际试验样本。
