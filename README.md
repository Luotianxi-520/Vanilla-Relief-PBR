# Vanilla Relief PBR（原版浮雕 PBR）

一个 Minecraft Java 版 LabPBR 1.3 材质包生成器。所有方块的颜色保持原版不变，只额外加入 PBR 数据：表面凹凸（法线和高度）、粗糙度、金属反光和自发光。配合 Complementary 等光影的 labPBR 模式，方块会有立体感和光泽；不开光影时和原版看起来一样。

整个材质包由一个脚本 `tools/generate_pack.py` 从原版客户端 jar 自动生成，没有手绘贴图。

> 测试环境：**Minecraft 1.21.11（Fabric + Iris + Sodium）**，光影 **Complementary Reimagined r5.10.1**。生成的 zip 仍沿用开发时的名字 `LabPBR_Test_32x`，这样版本号 `v<N>` 能接着往下排。

## 材质包内容

| 项目 | 说明 |
|---|---|
| 覆盖范围 | 1.21.11 jar 中 1111 张方块贴图里的 1098 张 |
| 保持原版 | `water_still`、`water_flow`、`water_overlay`（水由光影渲染），`destroy_stage_0`–`9`（破坏裂纹叠加层） |
| 分辨率 | 32×32（原版 16×16 最近邻放大 2 倍），动画贴图保留原有帧数 |
| 颜色贴图 | 与原版逐像素一致，包括透明通道。唯一例外：哭泣的黑曜石的紫色泪滴被提亮（见下文） |
| 动画 | 52 张动画贴图逐帧处理，`_n` 和 `_s` 带同样的动画 `.mcmeta` |
| 自发光 | 113 张贴图 |
| 金属 | 105 张贴图含金属像素 |
| 大小 | zip 约 3.6 MB，3497 个文件 |

不包含物品、实体（箱子、告示牌、生物）和界面贴图。

## 在游戏中使用

1. 把 `pack/LabPBR_Test_32xv<N>.zip` 复制到 `.minecraft/resourcepacks/`，或用脚本的 `--install` 参数（见下文）。
2. 资源包列表里**只启用一个版本**。
3. 在 Complementary 光影设置里把 **RP Support** 改成 **labPBR (RP Required)**。默认的 Integrated PBR+ 模式完全不读 `_n` 和 `_s`，材质包不会有任何效果。

可选的光影设置：

| 设置 | 作用 |
|---|---|
| Material Settings → Custom PBR Settings → **Custom Emission Intensity**（默认 100，最高 250） | 整体调节材质包的发光强度 |
| **Normal Map Strength** | 凹凸深度 |
| **POM** | 视差遮蔽，立体感更强，较吃性能 |
| 性能设置 → **Advanced Color Tracing**，再开 **World-Space Reflections** | 金属反射明显增强（正视约 0.47，默认约 0.25），较吃性能 |

## 生成原理

### 每张贴图的文件

```
assets/minecraft/textures/block/
  <name>.png          颜色（原版放大 2 倍）
  <name>_n.png        R,G = 法线 X,Y    B = AO    A = 高度
  <name>_s.png        R = 光滑度    G = F0 / 金属    B = 孔隙度或次表面散射    A = 自发光
  <name>.png.mcmeta   从原版复制（动画、mipmap 设置）
```

### 法线：默认 OpenGL

`_n.png` 使用 **OpenGL（Y+，绿色朝上）** 法线。LabPBR 规范要求 DirectX（Y−），但 Complementary 按原样读取 X/Y。如果在其他光影里凹凸上下颠倒，用 `--pack-normal directx` 重新生成。`source/` 里的单独贴图始终是 OpenGL。

### 凹凸

高度图根据原版像素推算，再用周期性 Sobel 滤波算出法线，所以平铺时没有接缝。

| 方式 | 用于 | 凸起 / 凹陷规则 |
|---|---|---|
| `struct` | 圆石、绿宝石块 | 按亮度阈值，暗的缝隙凹下去 |
| `sat` | 砖块 | 灰色砂浆（饱和度低）凹下去 |
| `planks` | 所有木板 | 深色板缝凹下去 |
| `frame` | 铁块、金块、钻石块 | 1 像素外框凹下去，面板带斜面 |
| `ore` | 所有 `*_ore` | 矿物颗粒凸起。颗粒的判定：颜色不在宿主石头（`stone` / `deepslate` / `netherrack`）的调色板里 |
| `lum` | 其他所有贴图 | 高度跟随亮度 |

凸起部分有 1–2 像素的斜面。镂空贴图的透明区域会被压平，避免轮廓出现假边。

### 材质规则

`RULES` 按贴图名用正则匹配，先匹配到的生效。每张贴图用了哪条规则写在 `pack/material_report.csv`。主要分组：

- **金属和宝石**：使用 LabPBR 金属值 **255**（以颜色作为 F0），光滑度接近最高。铁、金、铜、下界合金、粗矿块、铁栏杆、铁门、铁砧、炼药锅、漏斗、钟属于金属。按要求，钻石块、绿宝石块、青金石块、红石块、煤炭块、紫水晶、黑曜石、哭泣的黑曜石也按金属处理。
- **铜**：氧化程度越高越粗糙（`exposed` → `oxidized`），铜锈部分不是金属。
- **矿石**：矿物颗粒是金属并且发光，周围的石头保持哑光。
- **树叶、植物**：在 `_s` 蓝色通道写入次表面散射，光影下会透光。
- **玻璃、冰、蜂蜜块、黏液块**：光滑的非金属。
- **泥土、羊毛、陶瓦、混凝土、木头、砖石**：各自调过粗糙度和孔隙度。
- 没有匹配到的贴图使用石头规则（381 张，见报告）。

### 自发光（`_s` 透明通道）

labPBR 模式下，Complementary 只从 `_s` 透明通道读取发光，所以材质包给所有光源都写了发光值：

| 模式 | 贴图 | 发光的像素 |
|---|---|---|
| full | 岩浆、火、萤石、海晶灯、菌光体、蛙明灯、信标、下界传送门、发光地衣 | 全部像素，按亮度缩放 |
| bright | 火把、灯笼、末地烛、岩浆块、紫水晶芽 | 只有亮的像素 |
| pair | 熔炉、红石灯、蜡烛、铁轨、南瓜灯、重生锚等 | 与熄灭状态贴图不同的像素（`_on`/`_lit`/`_active` 对比关闭版本） |
| palette | 哭泣的黑曜石 | 黑曜石没有的颜色，也就是泪滴 |
| ore | 所有矿石 | 矿物颗粒，钻石和绿宝石为最大值 254 |

### 颜色贴图的例外：哭泣的黑曜石

Complementary 会用发光值乘以像素本身的颜色，而原版泪滴是深紫色，几乎不亮。脚本**只提亮泪滴像素**：HSV 明度 `v → 0.65 + 0.35·v`，色相不变。例如 `(43,1,120)` 变成 `(74,2,208)`。黑色的黑曜石部分保持原版。

## 测试中发现的 Complementary 特性

以下来自阅读 r5.10.1 光影源码，解释了脚本里几个数值的由来：

- **光滑度上限是 250。** 光滑度为 255 时，`reflections.glsl` 会计算 `log2(1 − smoothness²) = log2(0)`，把像素渲染成黑色。v13 里钻石矿、绿宝石矿的颗粒和哭泣的黑曜石的泪滴就是因此发黑。降到 250 后反射强度几乎不变。
- **金属反射有上限。** 反射混合量约为 `fresnel × sqrt1(smoothness²)`，再加上由金属值决定的 intense fresnel。即使数值拉满，只开屏幕空间反射时，正视金属也只混入约 25% 的反射画面。World-Space Reflections 能提高这个值。
- **金属值 255 比预设的 230/231 强约 10%**，因为光影按 G 通道的值缩放 intense fresnel。
- **发光上限约 3.0**（`alpha/255 × 0.03 × CUSTOM_EMISSION_INTENSITY`）。它会乘以颜色本身，而且不会照亮周围的方块。
- **材质值 240** 是光影的绿幕遮罩（只在开启 `GREEN_SCREEN_LIME` 时生效），材质包没有用到。

## 生成材质包

需要 Python 3 和 `numpy`、`Pillow`（开发环境：Python 3.15、numpy 2.5、Pillow 13）。

```bash
# 只生成到 pack/ 目录（zip 名为 LabPBR_Test_32x_dev.zip）
python tools/generate_pack.py

# 生成并以下一个版本号（v15、v16……）复制到测试实例
python tools/generate_pack.py --install

# 其他 Minecraft 版本或实例
python tools/generate_pack.py --jar "<路径>/<版本>.jar" --install "<路径>/resourcepacks"

# _n.png 使用 DirectX 法线，并跳过单独的源贴图
python tools/generate_pack.py --pack-normal directx --no-source
```

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--jar` | PCL 实例中 1.21.11-Fabric 的 jar | 读取原版贴图的客户端 jar |
| `--install [目录]` | 关闭；不写目录时为 1.21.11-Fabric 的 `resourcepacks` | 以 `LabPBR_Test_32xv<N>.zip` 复制过去，N = 已有最高版本 + 1，不会覆盖已有文件 |
| `--pack-normal` | `opengl` | `_n.png` 的法线方向 |
| `--no-source` | 关闭 | 不生成 `source/` |

完整生成一次约 10 秒。

`pack.mcmeta` 只声明了资源包格式 **75**（1.21.11），因为颜色贴图是从这个版本的 jar 复制的。要用于其他版本，请用 `--jar` 指向那个版本的 jar，并修改脚本里的 `min_format` / `max_format`。

## 目录结构

```
tools/generate_pack.py     生成脚本
pack/LabPBR_Test_32x/      最近一次生成的材质包（未打包）
pack/LabPBR_Test_32xv*.zip 各版本的 zip
pack/material_report.csv   每张贴图的规则、方式、帧数、金属和发光信息
source/<方块>/              单独贴图：albedo、roughness、metallic、normal_opengl、height
preview/                   打光预览图（光从左上方来，仅用于预览）
```

## 版本历史

| 版本 | 改动 |
|---|---|
| v1–v2 | 6 个程序绘制的测试方块（后来改为保持原版颜色） |
| v3 | 使用原版颜色，凹凸根据原版像素生成，OpenGL 法线 |
| v4 | 铁块、金块更光滑 |
| v5 | 新增钻石块、绿宝石块 |
| v6 | 完整版：1098 张贴图、材质规则、动画、光源发光 |
| v7 | 金属更亮；宝石和黑曜石按金属处理 |
| v8 | 修正矿石颗粒识别（改为按调色板判断） |
| v9 | 矿石和哭泣的黑曜石自发光 |
| v10–v11 | 发光接近 labPBR 上限；哭泣的黑曜石只有泪滴发光 |
| v12 | 钻石块、绿宝石块发光（v13 已撤回） |
| v13 | 钻石矿、绿宝石矿发光调到最大；提亮哭泣的黑曜石泪滴 |
| v14 | 光滑度上限改为 250，修复钻石矿、绿宝石矿颗粒和哭泣的黑曜石泪滴发黑 |

## 已知限制

- 只有方块贴图，物品和实体保持原版（没有 PBR）。
- 381 张贴图使用通用石头规则，凹凸合理，但材质没有单独调过。
- 自发光只让方块表面变亮，labPBR 模式下不会照亮周围的方块。
- 只在 Complementary Reimagined 上测试过。其他 LabPBR 光影（BSL、SEUS PTGI 等）应该读取相同的通道，但没有验证过。
