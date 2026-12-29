# 基于智能体的课程设计报告格式审查与修复系统

在仓库根目录运行。当前开发机已创建 .venv，Windows PowerShell 直接执行下面的命令。

~~~powershell
.\.venv\Scripts\python.exe -m course_review
~~~

浏览器打开 http://127.0.0.1:8765 ，点击“使用示例报告”，检查规范后点“审查并修复”。左右大纲按原段落对齐，展开格式差异和待复核项，可下载 JSON 审计单。仅三项校验通过才会提供 DOCX。Ctrl+C 停止服务。旧版 launch_gui.bat 仍指向历史 Gradio 项目。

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

支持单栏 Word Transitional .docx，上传上限 20 MiB，解压上限 128 MiB。正文直接段落是审查范围，跳过表格、页眉页脚、样式代码块和围栏，保护识别出的目录、列表、段首强调及配对大括号代码块。未声明的样式属性沿用原有继承关系或新挂载的 Word 样式。指定目标支持正文、一至三级标题及 H1 至 H3，示例如下。

> 一级标题三号黑体加粗居中，二级标题四号黑体左对齐，三级标题小四黑体加粗，正文小四宋体 1.5 倍行距首行缩进2字符段前0磅段后6磅

离线支持常用中文字号、磅值、字体、加粗、对齐、段前后间距、首行缩进及倍数行距。模型模式通过 Pydantic 接收复杂表达，确定性解析完整匹配时优先使用本地结果。差异会展示在审计页面。模型仅接收规则和模糊候选的局部窗口。全文基线仅在评测命令显式加 --model 时调用。

## 模型接入

默认离线。DeepSeek 使用下列入口，密钥文件应包含一个密钥。启动时仅传路径，浏览器勾选“启用模型辅助”后在进程内加载，目标固定为官方接口。开发时官方推理返回 HTTP 402。

~~~powershell
python -m course_review --deepseek-key-file "$env:USERPROFILE\Desktop\key.txt" --model deepseek-flash
~~~

其他 OpenAI 兼容服务读取 COURSE_MODEL、COURSE_BASE_URL、COURSE_API_KEY，默认采用 function_calling。支持结构化 JSON 的本机服务可设置 COURSE_METHOD=json_schema。以下命令复现本机实验，需已下载模型并启动服务。运行时文件位于本机忽略目录 .tmp；模型来源和散列见开发实录。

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
