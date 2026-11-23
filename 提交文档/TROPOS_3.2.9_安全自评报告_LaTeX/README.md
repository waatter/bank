# TROPOS 3.2.9 安全自评报告

本目录是安全自评报告的 LaTeX 源码，使用科研工作流 kit 的 paper 日常中文排版，封面使用 TROPOS 项目标识，无 FDU 标志或底纹。

在本机安装 XeLaTeX、latexmk 与相应字体后运行 `latexmk -xelatex main.tex`，生成 main.pdf。实际字体及 TeX 包依赖见 paper.cls。

`evidence/` 收录测试记录、测试后工作区观察和独立静态代码复核；测试与结论适用范围请见正文。原始 Word 文件不受影响。

修订版 2.1（2026 年 11 月 21 日）补充机构数据接入的信任边界说明，并把测试证据更新为 11 月 21 日复跑记录（Python 473 项、472 通过、1 跳过；Node 101 项通过），11 月 2 日基线记录保留在 evidence/。
