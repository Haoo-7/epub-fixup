<p align="center">
  <img src="./assets/readme/hero.png" width="100%" alt="epub-fixup：把脚注错乱、目录塌陷的中文学术 EPUB 修成标准 EPUB 3.0，通用适配主流阅读器">
</p>

中文学术与社科类电子书（尤其是经二次转换或早期排版的 EPUB）常出现**脚注丢失/重复生成、注号与正文脱节、多级目录塌陷、数字开头非法 ID 与路径字符混淆**等问题。**`epub-fixup`** 提供一套**不覆盖原书、以逐条映射校验收尾**的 Agent Skill 与 Python 工具集，将混乱底本修成符合 **EPUB 3.0 规范（EPUBCheck 5.4.0 / EPUB 3.4 规则零错误，保留 EPUB 2 `toc.ncx` 向后兼容）** 的标准电子书，通用于各类标准 EPUB 阅读器，并可选叠加 KOReader 页底与微信读书个人上传弹窗优化。

> **免责与版权边界**：本仓库仅包含通用修复流程规范、标准库校验/打包工具、流水线原语及**内存合成测试夹具（synthetic fixtures）**，**不含任何受版权保护的书籍正文、扫描 PDF 或第三方闭源阅读器插件代码**。请仅对个人合法持有的 EPUB 文件使用本工具。

---

## 修复前 vs. 修复后：到底改了什么

<p align="center">
  <img src="./assets/readme/mechanism-compare.svg" width="100%" alt="修复前后结构对照：对比无序图标嵌套链接、跨文件断链、非法 ID 与空壳分卷页等常见病灶与修复后标准 EPUB 3.0 语义脚注、可选微信弹窗注号及三树合一导航">
</p>

- **通用 EPUB 3 / EPUB 2 阅读器（规范兼容，如 Apple Books、Thorium、Foliate、Calibre 等）**：采用 W3C / DPUB-ARIA 标准脚注语义（`epub:type="noteref"/"footnote"` + `role="doc-noteref"/"doc-footnote"` + `role="doc-backlink"`）、`nav.xhtml` + `toc.ncx` 双导航以及普通 `<a href>` 双向跳转，符合现代 EPUB 3.0（及 EPUBCheck 3.4 校验规则）并兼顾旧版阅读器；如无需微信读书弹窗，建议直接保留**纯文字注号 `[1]`**，可原生跟随各阅读器的字体、字号与暗黑模式反色。（注：本仓库实机验证主要围绕 KOReader、微信读书及官方 EPUBCheck，上述其他阅读器为基于标准规范的通用兼容。）
- **KOReader（Kindle / 桌面）**：在标准语义脚注上附带 `-cr-hint: footnote-inpage` 与 `xback` 回链，保证页底脚注识别与分页；不盲删 `epub:type` 或误加 `footnote-ignore`。
- **微信读书（个人上传弹窗，可选叠加层）**：`epub_weread_pipeline.py` 可将正文注号渲染为 `img.qqreader-footnote` 并严格保持 `data-wr-co` → `alt` → `class` → `src` 有序属性，同时按小节拆分独立 spine XHTML，防止空壳分卷页被吞并层级。由于该模式下正文 `[1]` 为透明深灰 PNG 图标（而非矢量文字），若主要在其它阅读器本地阅读，可按 `SKILL.md` 选择纯文字模式交付。
- **多端同步与二次转换**：先离线取证设备实际副本，保护同步身份与原坐标源缓存；不拿普通直传本冒充同步验收，不以清空全局缓存掩盖转换链路缺陷。

---

## 快速上手

### 1. 仅用 Python 3.9+ 标准库做结构体检与安全打包

无需安装任何第三方包，直接对任意 EPUB 做逐条脚注与结构检查：

```bash
python scripts/check_epub.py your-book.epub --json
```

`check_epub.py` 会核验 `mimetype` 存储顺序、OPF/NCX 完整性、内部链接与 `#fragment`、重复 ID、嵌套 `<a>`/`<p>`，并逐条断言**正文引注 ↔ 注释容器 ↔ 显示标签 ↔ 回链**一一对应。

将修复后的资源目录重新打包为 EPUB（目标文件已存在时**拒绝覆盖**）：

```bash
python scripts/make_epub.py unpacked-dir/ output-fixed.epub
```

### 2. 作为 Agent Skill 安装

`epub-fixup` 遵循开放的 **Agent Skills** 规范，可直接在支持该规范的多类编程 Agent 中使用。可通过 CLI 安装、让 AI 助手直接读取安装，或手动克隆到目标技能目录：

```bash
npx skills add Haoo-7/epub-fixup
```

也可以在对话框中直接对你的 Agent 发送自然语言安装提示：

```text
请帮我安装这个 Agent Skill：https://github.com/Haoo-7/epub-fixup
```

或手动克隆到你的 Agent 技能目录：

```bash
git clone https://github.com/Haoo-7/epub-fixup.git ~/.agents/skills/epub-fixup
```

<details>
<summary>常见宿主目录与触发方式参考</summary>

| 场景 | 目标路径示例 |
| --- | --- |
| 通用跨平台技能目录 | `~/.agents/skills/epub-fixup` |
| 按项目局部启用 | `<your-project>/.agents/skills/epub-fixup` |
| 作为参考资料挂载 | 直接让 Agent 读取本仓库根部的 `SKILL.md` |

安装后可向 Agent 直接描述待修 EPUB 路径、目标阅读器（如通用 EPUB 3 阅读器、KOReader 页底，或微信读书弹窗兼容）及是否需要补充二级目录或配合扫描底本核字。

</details>

### 3. 调用可复用 EPUB 3 批处理流水线

处理路径混淆、自动拆节与标准脚注迁移（含可选微信弹窗注号）时，安装可选依赖：

```bash
pip install -r requirements.txt
```

`scripts/epub_weread_pipeline.py` 提供可组合的核心原语，便于针对不同书籍的目录层级或注释样式编写轻量适配脚本：

- **安全读入与路径去混淆**：`read_epub_mem(..., deobfuscate=True)` 在内存中重写含 `*`、`:`、`\` 的非法资源路径及 CSS `url(...)` 引用。
- **ID 与目录树规范化**：`ncx_to_toc_tree`、`ensure_unique_ids`、`split_book_by_toc` 按真实层级边界拆分大文件，对齐 `h1`–`h4`。
- **标准脚注与图标渲染**：`render_notes_and_markers` 写入同文件标准语义容器（`epub:type="footnote"`、`-cr-hint: footnote-inpage`）与有序 `qqreader-footnote` PNG 注号。
- **三端导航与规范清理**：`build_nav_xhtml`、`build_ncx`、`update_html_toc_if_present`、`finalize_opf_epub3`、`sanitize_css_and_svgs`、`write_epub_zip`。

---

## 配置、兼容范围与适用边界

- **配置与凭据**：**无需额外配置、无需 API Key 或外部账号登录**。如需生成微信读书注号图标，可通过 `make_note_icons.py --font` 或环境变量 `EPUB_FIXUP_FONT` 指定本地 CJK 字体；未指定时自动探测系统字体目录。
- **数据去向与文件安全**：所有读写与校验均在本地离线完成，**不向任何远端服务上传书籍内容或阅读数据**；所有写入工具在目标已存在时默认拒绝覆盖。
- **依赖与运行环境**：
  - `check_epub.py` 与 `make_epub.py` 仅依赖 Python 3.9+ 标准库（Windows 可用 `py -3` 或 `python`，macOS / Linux 可用 `python3`）。
  - `epub_weread_pipeline.py` 与 `make_note_icons.py` 依赖 `lxml` 和 `Pillow`；规范级验证可选安装本机 Java 与 `EPUBCheck`。
  - 全套自动化测试已在 **Windows（Python 3.14）** 实机通过；macOS 与 Linux 脚本（含 `make_epub.sh`）已按跨平台路径处理，但尚未在本仓库中逐一实机验证。
- **适用边界**：不用于纯 PDF 转 EPUB、阅读器插件功能开发、DRM 解密绕过或受版权保护书目的分发。

---

## 安全重构流水线

<p align="center">
  <img src="./assets/readme/pipeline-flow.svg" width="100%" alt="五步安全重构流程：只读取证、规范拆章、双端脚注、三端目录、分层验收">
</p>

流水线在设计上将「改动」与「验证」强绑定：

1. **绝不原地改写输入**：输出路径已存在时 `write_epub_zip` 与 `make_epub.py` 均主动报错退出。
2. **正文与二进制零暗改**：保留原始图片与字体字节；`scan_suspicious_chars` 仅标记替换符、私用区字符与乱码候选，不擅自凭语感替换正文。
3. **不靠总数相等蒙混过关**：既核对 `noteref == note_targets == qqreader`，也逐条校验 `id`、`href` 与回链指向。

---

## 运行验证与仓库结构

在仓库根目录执行全套回归测试（全部使用内存中合成的 EPUB 夹具）：

```bash
python -B -X utf8 -m unittest discover -s evals -p "test_*.py" -v
```

- `evals/test_tools.py`：20 项标准库校验器与打包器回归用例（覆盖非法回链、标签不匹配、孤注、多对一共享注释、跨文件注释、非法 UTF-8 及中文路径 CLI UTF-8 输出）。
- `evals/test_pipeline.py`：3 项合成 EPUB 流水线用例（覆盖多节拆分、数字开头 ID 修复、跨文件注释迁移、有序图标渲染、`*:` 路径去混淆、字符扫描及 `EPUB_FIXUP_FONT` 校验）。
- 建议配合官方 `EPUBCheck` 对最终输出复核，确保 `0 fatal / 0 error / 0 warning`。

<details>
<summary>仓库完整目录结构与参考文档索引</summary>

```text
epub-fixup/
├── SKILL.md                        # Agent Skill 主指令与决策路由
├── README.md                       # 仓库说明（本文件）
├── LICENSE                         # MIT 开源许可证
├── requirements.txt                # 可选依赖（lxml、Pillow）
├── .gitignore
├── assets/
│   └── readme/
│       ├── hero.png                # Hybrid SVG 合成主视觉（1800×690 透明圆角 PNG）
│       ├── mechanism-compare.svg   # 病灶 vs. 标准 EPUB 3.0 结构对照图
│       ├── pipeline-flow.svg       # 五步安全重构流程图
│       └── source/                 # Hero 可编辑布局源码、透明主体图与生成提示词
├── references/
│   ├── weread-footnotes.md         # 脚注结构、微信弹窗兼容及转换链取证经验
│   └── rebuild-workflow.md         # 多级目录同步、按节拆章与扫描底本核字工作流
├── scripts/
│   ├── check_epub.py               # 纯标准库 EPUB 结构与逐条脚注映射检查器
│   ├── make_epub.py                # 纯标准库安全打包器（拒绝覆盖既有目标）
│   ├── make_epub.sh                # make_epub.py 的 Shell 入口
│   ├── make_note_icons.py          # 可选 Pillow 注号 PNG 图标生成器
│   └── epub_weread_pipeline.py     # 可复用的 EPUB 3 拆章、脚注迁移与打包流水线库
└── evals/
    ├── evals.json                  # 10 个端到端修复与验收行为评测场景
    ├── test_tools.py               # check_epub.py / make_epub.py 标准库回归测试
    └── test_pipeline.py            # epub_weread_pipeline.py 合成样本回归测试
```

深入经验请参阅 [references/weread-footnotes.md](references/weread-footnotes.md) 与 [references/rebuild-workflow.md](references/rebuild-workflow.md)。

</details>

---

## 许可

本项目基于 [MIT License](LICENSE) 开源。
