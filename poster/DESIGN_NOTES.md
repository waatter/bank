# TROPOS v3.2.10 决赛路演 A2 海报设计说明（V3 素宣融合饱满版）

## 1. 交付文件一览
- **高精印刷 PDF**：`poster/TROPOS_Final_Poster_A2_Print.pdf`（单页，精确 A2 纵向 `420 × 594 mm` / `1191.12 × 1684.08 pts`）
- **高清预览图**：`poster/TROPOS_Final_Poster_A2_Preview.png`（200 DPI，`3309 × 4678 px`）
- **可编辑设计源文件**：
  - `poster/tropos-poster-a2.html`
  - `poster/poster.css`
  - `poster/fonts.css`（本地离线艺术字体包，映射 `assets/fonts/` 中 297 个分片）
  - `poster/assets/`（`cosmograph-art.png`、`header-ink-horizon.png`、`tropos-mark-ink.svg`、`fonts/`）
  - `poster/build.sh`

## 2. V3 视觉体系与字号规格
1. **去黑底融卷（全幅宣纸统一美学，严格零绿色）**：
   - 全版统一温润宣纸底色（`#F6F1E6`），第二重「随境之枢」以极浅古籍淡米裱框承托横向舒展的浅底水墨山水浑仪（`cosmograph-art.png`），山岚水墨自然延展入四象文字区，四个角色与画卷融为一体。
2. **艺术字体与 A2 现场舒适阅读字号（折合 10–15 pt 正文与 71 pt 主标）**：
   - 雕塑级特粗主标：`Noto Serif SC` 900（`25 mm` ≈ `71 pt`）
   - 东方毛笔书法与四象大字：`Ma Shan Zheng`（`10.8 mm` 四象、`7.4 mm` 竖排题记、`6.8 mm` 卷尾金句）
   - 雅致策展题名与希腊铭文：`ZCOOL XiaoWei` + `Cinzel` + `Cormorant Garamond`（`13.8 mm` 超大实验数字锚点）
   - 核心正文：`4.85 mm`（≈ `13.8 pt` 卷首导语）、`3.7–4.2 mm`（四象说明）、`3.85–3.95 mm`（≈ `11 pt` 场景与数据来源正文）、`3.55 mm`（≈ `10 pt` 人物与脚注）
3. **建筑级对齐与零空洞节奏**：
   - 第三重与第四重共享贯通的 `220 mm | 10 mm | 156 mm` 纵向中缝与等高基线；五个横向篇章均匀铺满 A2 版心，消除空洞缝隙与单字孤行。

## 3. 事实来源与口径核验（对应 `waatter/bank` `main` 分支 `v3.2.10`）
- 产品定位与四位协作者：`README.md`、`TROPOS_完整项目策划书_v1.0.md`
- 31 节点现金路径与知远算例：`提交文档/TROPOS_3.2.9_技术文档_LaTeX/sections/03_financial.tex`
- 数据边界与接入：`docs/系统架构与数据授权说明.md`、`docs/财经与机构接入说明.md`、`docs/TROPOS_3.2.10_更新说明.md`
- 评测证据：`reports/evaluation.md`（48 场景）、`reports/life-planning.md`（30 案例）、`reports/redteam.md`（62/62）、`reports/v3-holdout-regression-01.md`（38/40）、`reports/v3-profile-comparison-regression-01.md`（12 例真实模型对照）及 `docs/TROPOS_3.2.10_更新说明.md`（645 项 Python / 130 项 Node 发布检查）。
