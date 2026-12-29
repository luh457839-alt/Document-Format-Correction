# 受控故障注入与评测记录

## 2026-12-29 23:14–23:21

按开题报告第五节表 2 实现 benchmark.py 和 test_benchmark.py。训练与评测均读取 python-docx 文档，经 scan 生成 paraId 对应关系。首个冒烟测试覆盖样本、标签和分类器预测，1 项通过。之后补充独立输出验证、失败分母和离线四组流程测试。代码审查发现用 -m 启动时 __main__ 与 workflow 导入的模块拥有不同缓存，因此预热显式调用 workflow 使用的同一个 train，避免把首次训练耗时计入一个对照组。为覆盖浅层消融，在直接冲突之外以 35% 的抽样概率将字号和加粗移至自定义段落样式。

### 样本和标签

- generate 先构造 Heading 1 至 3 的单栏报告，包含中文章节、数字、多级和无编号形式、手敲列表、自动列表、段首加粗、上下文正文、斜体、上标、OMML、页眉和表格。记录段落原始角色后，替换标题样式、清除显式大纲、随机设置对齐、字体、字号和加粗。结构化标签与合成段落由同一生成器建立对应，每份 19 个扫描段落，其中标题 7 个、正文 8 个、跳过 4 个。训练固定种子 7919，共 8 份，LightGBM 单线程 32 棵树，二分类目标为角色大于 0。评测种子默认 42。两者共用生成模板，独立种子仅控制随机变异，跨模板和真实语料泛化能力尚待验证。
- inject 读取已有规范标题的 DOCX，将源大纲用作标签并注入冲突，自动列表标为 -1。手敲列表、段首强调等需人工复核。labels 给真实文档创建带稳定 ID 的副本，按已有大纲生成草稿。人工核对副本中每个有效段落，在同名 JSON 里为八位十六进制 paraId 填写 -1（保护）、0（正文）或 1 至 3（标题）。缺少或多余 ID、非法角色均拒绝评测。请分别评测真实集与合成集。

### 命令

在仓库根目录使用新的样本目录。模型模式使用 evaluate 的 --model 开关。

~~~powershell
./.venv/Scripts/python.exe -m course_review.benchmark generate output/synthetic --count 5 --seed 42
./.venv/Scripts/python.exe -m course_review.benchmark inject standard.docx output/mutants/example.docx
./.venv/Scripts/python.exe -m course_review.benchmark labels report.docx output/real/example.docx
./.venv/Scripts/python.exe -m course_review.benchmark evaluate output/synthetic output/results
~~~

### 计分口径

每个文件依次执行 llm（全文）、shallow（表层属性）、local（仅初筛）、style（仅挂样式）、full（完整流程）。离线省略 llm 并标记不可用，其余四组使用离线工作流。写出逐文档的 evidence.jsonl、汇总的 summary.json、六指标图 metrics.png。JSONL 包含原始输入摘要、真实标签、每段预测、错误、门禁、模型调用次数、用量和耗时。产出文档时还包含输出摘要、目标与实际解析规则、独立校验的指纹、未达标及误改段落 ID。

- F1 对全部文档按段合并，取真实或预测出现的各角色的宏平均。缺失预测计入对应真实角色的漏检。
- FA 分母为所有真实标题，分子为角色正确且 writer.verify 按统一默认规范复核合格的标题。style 也在流程外接受相同验证。真实集包含原本已合规标题时，此项表示最终达标率。
- HFR 分母为有输出的文档中全部真实非标题。计入丢失的非标题、新改成标题的非标题和内容或格式 XML 改动的保护段落。正常正文的合法排版调整不计。无可评估分母时为 null。
- preservation 为独立指纹校验通过的文档数除以输入数，包含文本、公式、媒体和其他未授权部件变化的检查。回滚未输出时计为未通过，FA 不计成功。对照 outputs 查看实际产出数。
- tokens 和 elapsed_ms 按文档平均。用量缺失时报告 null，离线 0 代表未调用模型。耗时取 review 内计时，排除训练预热和外部评测。组顺序固定，进程首次加载及缓存可能影响计时。

### 实际验证

运行 ./.venv/Scripts/python.exe -m unittest course_review.test_benchmark course_review.test_perception，9 项通过，用时 5.702 秒。另在内存中对 samples(42, 5) 逐份运行 check_package，5 份均通过。临时目录的 inject 和 labels 命令各回读到 19 个标签。离线测试覆盖四组、汇总、原始证据及图表生成。本记录只涵盖工程验证，未运行在线模型，未采集真实学生报告。
