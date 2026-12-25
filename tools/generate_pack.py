"""Generate a full LabPBR 1.3 resource pack that keeps the vanilla look.

For every block texture in the client jar (except water and block-breaking overlays):
  * albedo  = the vanilla texture, nearest-neighbour 2x (16 -> 32 px). Pixel-identical look,
              alpha kept exactly, vanilla .mcmeta (animation / mipmap strategy) copied alongside.
  * _n.png  = OpenGL (Y+) normals by default, AO in blue, height in alpha.
  * _s.png  = perceptual smoothness, F0 / LabPBR metal id, porosity or subsurface, emission.
  Relief and material values come from name-based rules (RULES / emission rules below) plus the
  vanilla pixel structure (dark joints recessed, raised parts bevelled, ore specks raised, ...).
  Animated textures are processed frame by frame; _n/_s get the same animation .mcmeta.

Outputs (relative to project root):
  source/<block>/       separate maps: albedo, roughness, metallic, normal_opengl, height
  pack/LabPBR_Test_32x/ unpacked resource pack
  pack/LabPBR_Test_32xv<N>.zip
  pack/material_report.csv   which rule each texture used
  preview/              shaded sample sheets

Usage:
  python tools/generate_pack.py [--jar <client.jar>] [--install [<resourcepacks dir>]]
                                [--pack-normal opengl|directx] [--no-source]

--install copies the zip as LabPBR_Test_32xv<N>.zip, N = highest existing version + 1
(an unsuffixed LabPBR_Test_32x.zip counts as v1). Existing zips are never overwritten.
"""
import argparse
import csv
import io
import json
import re
import shutil
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from PIL import Image

K = 2  # upscale factor (16 px vanilla -> 32 px)
SMOOTH_MAX = 250  # see the note where _s.png is written
ROOT = Path(__file__).resolve().parent.parent
PACK_NAME = "LabPBR_Test_32x"
BLOCK_DIR = "assets/minecraft/textures/block/"
DEFAULT_JAR = r"D:\mc\PCL 正式版 2.10.3\.minecraft\versions\1.21.11-Fabric\1.21.11-Fabric.jar"
DEFAULT_INSTALL = r"D:\mc\PCL 正式版 2.10.3\.minecraft\versions\1.21.11-Fabric\resourcepacks"

# Left to vanilla entirely: Complementary renders water itself; breaking cracks are overlays.
SKIP = re.compile(r"^(water_(still|flow|overlay)|destroy_stage_\d+)$")


# ---------------------------------------------------------------- materials

@dataclass(frozen=True)
class Mat:
    style: str = "lum"        # lum | struct | sat | planks | frame | flat | ore
    thr: float = 0.30         # struct: normalised luminance at/above which a pixel is raised
    detail: float = 0.35      # how much pixel luminance modulates height
    cap: int = 1              # bevel width in output pixels
    low: float = 0.50         # height of recessed pixels
    top: float = 0.62         # height of raised pixels
    rough: float = 0.80       # perceptual roughness of raised / main surface
    rough_var: float = 0.10   # extra roughness on darker pixels
    rough_gap: float = 0.95   # roughness of recessed pixels
    f0: int = 10              # dielectric F0 byte (0-229)
    metal: str = ""           # "" | all | grey | copper
    # 255 = LabPBR "albedo as F0" metal. Complementary scales reflection strength with this byte,
    # so 255 gives the strongest metal response it allows (230/231 predefined metals are ~10% weaker).
    metal_id: int = 255
    metal_rough: float = -1   # roughness override for metal pixels (-1 = keep)
    blue: int = 30            # _s blue: porosity 0-64, subsurface 65-255
    blue_gap: int = -1        # blue for recessed pixels (-1 = same)
    strength: float = 2.2     # normal strength


STONE = Mat(strength=2.4)
METAL_PLATE = Mat(style="frame", detail=0.10, cap=2, low=0.45, top=0.85, rough=0.0, rough_var=0.02,
                  rough_gap=0.06, metal="all", blue=0, strength=1.6)
# Gems / glassy minerals: user wants metal-like shine, so they use the metal path too
# (reflections tinted by their own colour, maximum Complementary reflection strength).
GEM = Mat(detail=0.30, rough=0.0, rough_var=0.03, metal="all", blue=0, strength=2.0)
FOLIAGE = Mat(detail=0.30, top=0.70, rough=0.70, rough_var=0.15, blue=180, strength=1.4)
WOOD = Mat(detail=0.35, top=0.75, rough=0.72, rough_var=0.10, blue=12, strength=2.2)
EARTH = Mat(detail=0.40, rough=0.95, rough_var=0.04, blue=60, strength=2.2)
BRICKS = Mat(style="struct", thr=0.30, detail=0.10, cap=2, low=0.35, top=0.85, rough=0.84, rough_var=0.06,
             rough_gap=0.94, blue=40, blue_gap=55, strength=2.6)

# first match wins; order = specific -> general
RULES = [
    # --- the eight hand-tuned test blocks (unchanged since v5)
    (r"^stone$", STONE),
    (r"^cobblestone$", Mat(style="struct", thr=0.25, detail=0.20, cap=2, low=0.30, top=0.85, rough=0.80,
                           rough_var=0.08, rough_gap=0.95, blue=30, blue_gap=50, strength=2.6)),
    (r"^oak_planks$", Mat(style="planks", detail=0.10, cap=2, low=0.35, top=0.80, rough=0.68, rough_gap=0.88,
                          blue=12, strength=2.2)),
    (r"^bricks$", Mat(style="sat", detail=0.08, cap=2, low=0.35, top=0.85, rough=0.84, rough_var=0.06,
                      rough_gap=0.94, blue=45, blue_gap=55, strength=2.6)),
    (r"^iron_block$", METAL_PLATE),
    (r"^gold_block$", METAL_PLATE),
    (r"^diamond_block$", METAL_PLATE),
    (r"^emerald_block$", Mat(style="struct", thr=0.30, detail=0.06, cap=1, low=0.40, top=0.85, rough=0.0,
                             rough_var=0.03, rough_gap=0.06, metal="all", blue=0, strength=2.0)),

    # --- translucent / glassy
    (r"^(glass|tinted_glass|\w+_stained_glass|glass_pane_top|\w+_stained_glass_pane_top)$",
     Mat(style="flat", detail=0.08, top=0.8, rough=0.03, rough_var=0.02, f0=25, blue=0, strength=0.6)),
    (r"^(ice|packed_ice|blue_ice|frosted_ice_\d)$",
     Mat(detail=0.15, rough=0.06, rough_var=0.08, f0=18, blue=0, strength=1.0)),
    (r"^honey_block_", Mat(style="flat", detail=0.1, rough=0.04, f0=25, blue=0, strength=0.8)),
    (r"^slime_block$", Mat(style="flat", detail=0.1, rough=0.08, f0=20, blue=120, strength=0.8)),
    (r"^nether_portal$", Mat(style="flat", detail=0.1, rough=0.10, f0=20, blue=0, strength=0.3)),

    # --- ores (specks raised; mineral properties in ORE_MINERALS)
    (r"_ore$", Mat(style="ore")),

    # --- metals
    (r"^netherite_block$", Mat(detail=0.25, top=0.75, rough=0.04, rough_var=0.06, metal="all",
                               blue=0, strength=1.8)),
    (r"^raw_iron_block$", Mat(detail=0.45, rough=0.25, rough_var=0.12, metal="all", blue=0)),
    (r"^raw_gold_block$", Mat(detail=0.45, rough=0.20, rough_var=0.12, metal="all", blue=0)),
    (r"^raw_copper_block$", Mat(detail=0.45, rough=0.25, rough_var=0.12, metal="all", blue=0)),
    (r"copper|lightning_rod", Mat(detail=0.20, top=0.75, rough=0.12, rough_var=0.08, metal="copper",
                                  f0=14, blue=0, strength=1.8)),  # roughness by oxidation
    (r"^(iron_bars|iron_door_(top|bottom)|iron_trapdoor|iron_chain|chain|heavy_core\w*)$",
     Mat(detail=0.25, top=0.75, rough=0.12, rough_var=0.08, metal="all", blue=0, strength=1.8)),
    (r"anvil|^cauldron|^hopper", Mat(detail=0.30, top=0.75, rough=0.18, rough_var=0.10, metal="all",
                                     blue=0, strength=2.0)),
    (r"^bell_", Mat(detail=0.20, top=0.75, rough=0.05, metal="all", blue=0, strength=1.6)),
    (r"(^|_)rail(_|$)|^(soul_|copper_)?lantern$|tripwire_hook",
     Mat(detail=0.25, top=0.75, rough=0.70, metal="grey", metal_rough=0.12, blue=12)),

    # --- gems / minerals / glazed
    (r"^lapis_block$", GEM),
    (r"^coal_block$", replace(GEM, detail=0.35, rough=0.05, rough_var=0.05)),
    (r"^redstone_block$", GEM),
    (r"^(amethyst_block|budding_amethyst)$", replace(GEM, detail=0.35)),
    (r"amethyst_(cluster|bud)$|_amethyst_bud$", replace(GEM, detail=0.25, top=0.75, strength=1.5)),
    (r"quartz", Mat(detail=0.25, top=0.75, rough=0.25, rough_var=0.08, f0=40, blue=0, strength=1.8)),
    (r"^(crying_)?obsidian$", GEM),
    (r"glazed_terracotta", Mat(detail=0.20, top=0.75, rough=0.12, rough_var=0.08, f0=30, blue=0, strength=1.6)),
    (r"terracotta", Mat(detail=0.20, rough=0.85, rough_var=0.05, blue=40, strength=1.8)),
    (r"concrete_powder", replace(EARTH, detail=0.35)),
    (r"concrete", Mat(detail=0.15, rough=0.55, rough_var=0.05, f0=12, blue=10, strength=1.6)),
    (r"wool|carpet", Mat(detail=0.35, rough=0.98, rough_var=0.02, blue=38, strength=1.8)),
    (r"^(snow|powder_snow)$", Mat(detail=0.30, rough=0.55, rough_var=0.10, f0=14, blue=140, strength=1.6)),
    (r"prismarine", Mat(detail=0.30, rough=0.45, rough_var=0.10, f0=20, blue=20)),

    # --- wood
    (r"planks", Mat(style="planks", detail=0.10, cap=2, low=0.35, top=0.80, rough=0.68, rough_gap=0.88,
                    blue=12, strength=2.2)),
    (r"_log(_top)?$|_wood$|_hyphae$|^(crimson|warped)_stem|^stripped_|mushroom_(stem|block)$|bamboo_(block|mosaic)",
     WOOD),
    (r"door|bookshelf|crafting_table|barrel|note_block|jukebox|composter|scaffolding|ladder|lectern|loom|"
     r"_table_|beehive|bee_nest|shelf|campfire_log|chest|crafter", replace(WOOD, detail=0.30)),

    # --- leaves / plants (subsurface scattering in _s blue)
    (r"leaves", Mat(detail=0.40, top=0.70, rough=0.55, rough_var=0.20, blue=200, strength=1.8)),
    (r"^(grass_block_top|moss_block|grass_block_side_overlay|pale_moss_block)$",
     Mat(detail=0.35, rough=0.90, rough_var=0.05, blue=40)),
    (r"short_grass|tall_grass|dry_grass|fern|vines?(_|$)|sapling|propagule|dandelion|poppy|orchid|allium|"
     r"bluet|tulip|daisy|cornflower|lily|wither_rose|sunflower|lilac|rose_bush|peony|torchflower|pitcher|"
     r"petals|wildflowers|leaf_litter|eyeblossom|cactus_flower|bush|seagrass|kelp|sugar_cane|dripleaf|"
     r"spore_blossom|hanging_roots|hanging_moss|azalea|moss_carpet|roots|sprouts|fungus|mushroom|lichen|"
     r"stage|_crop|_stem|wart|cocoa|bamboo|berr|chorus|sculk_vein|firefly", FOLIAGE),

    # --- masonry
    (r"bricks|tiles", BRICKS),
    (r"cobble", Mat(style="struct", thr=0.25, detail=0.20, cap=2, low=0.30, top=0.85, rough=0.80,
                    rough_var=0.08, rough_gap=0.95, blue=30, blue_gap=50, strength=2.6)),
    (r"^polished_|^smooth_stone|^smooth_basalt", Mat(detail=0.20, top=0.70, rough=0.45, rough_var=0.10, f0=14,
                                                     blue=10, strength=1.8)),

    # --- loose ground
    (r"^(dirt|coarse_dirt|rooted_dirt|podzol_\w+|mycelium_\w+|farmland\w*|dirt_path_\w+|mud|clay|gravel|sand|"
     r"red_sand|suspicious_\w+|soul_sand|soul_soil|grass_block_side|grass_block_snow|packed_mud)$", EARTH),
    (r"^hay_block", Mat(detail=0.35, rough=0.90, blue=50)),
]
RULES = [(re.compile(p), m) for p, m in RULES]

ORE_MINERALS = {  # speck properties: (f0 or metal id, roughness)
    # every ore speck uses the metal path (255) for maximum shine, as requested
    "iron": (255, 0.10), "gold": (255, 0.05), "copper": (255, 0.10), "diamond": (255, 0.0),
    "emerald": (255, 0.0), "lapis": (255, 0.05), "redstone": (255, 0.05), "coal": (255, 0.15), "quartz": (255, 0.05),
}
# emission of ore specks (glow colour = the speck colour). Complementary labPBR emission is
# alpha/255 * 0.03 * CUSTOM_EMISSION_INTENSITY (max ~3.0 at the default 100), so specks sit near the top.
# Coal specks are near-black, so even full emission shows only faintly.
ORE_GLOW = {"iron": 0.90, "gold": 0.95, "copper": 0.90, "diamond": 1.0, "emerald": 1.0, "lapis": 1.0,
            "redstone": 1.0, "coal": 0.60, "quartz": 0.90}
COPPER_ROUGH = {"": 0.03, "exposed": 0.10, "weathered": 0.20, "oxidized": 0.35}

# ---- emission (stored in _s alpha). In labPBR mode Complementary takes light-source glow only from here.
EMIT_FULL = [  # whole texture glows, brightness follows pixel luminance
    (r"^(lava_still|lava_flow|firefly_bush_emissive|(soul_)?campfire_fire|(soul_)?fire_[01])$", 1.0),
    (r"^(glowstone|sea_lantern|shroomlight|\w*froglight\w*|beacon)$", 0.85),
    (r"^(nether_portal)$", 0.6),
    (r"^glow_lichen$", 0.5),
]
EMIT_BRIGHT = [  # only the bright pixels glow (flames, cracks, crystals)
    (r"(^|_)(torch|lantern)$|^end_rod$", 1.0),
    (r"^magma$", 0.9),
    (r"amethyst_(cluster|bud)$|_amethyst_bud$", 0.35),
]
EMIT_PAIR_MAP = {  # lit texture -> unlit texture; pixels whose colour the unlit one lacks glow
    "crying_obsidian": "obsidian",  # the purple tears; black obsidian stays dark
    "jack_o_lantern": "carved_pumpkin",
    "respawn_anchor_top": "respawn_anchor_top_off",
    "soul_campfire_log_lit": "campfire_log",
    "respawn_anchor_side1": "respawn_anchor_side0", "respawn_anchor_side2": "respawn_anchor_side0",
    "respawn_anchor_side3": "respawn_anchor_side0", "respawn_anchor_side4": "respawn_anchor_side0",
}
EMIT_PAIR_TOKEN = re.compile(r"_(on|lit|active|bloom)(?=_|$)")
EMIT_PAIR_WEAK = re.compile(r"rail|repeater|comparator|observer|sculk_sensor")


def resolve_mat(name):
    for pat, m in RULES:
        if pat.search(name):
            if m.metal == "copper":
                stage = next((s for s in ("exposed", "weathered", "oxidized") if s in name), "")
                m = replace(m, rough=COPPER_ROUGH[stage])
            return pat.pattern, m
    return "default", STONE


def resolve_emission(name, names):
    """Returns (mode, level, partner)."""
    if name == "crying_obsidian" and "obsidian" in names:
        return "palette", 1.0, "obsidian"
    if name in EMIT_PAIR_MAP and EMIT_PAIR_MAP[name] in names:
        return "pair", 0.85, EMIT_PAIR_MAP[name]
    for pat, lvl in EMIT_FULL:
        if re.search(pat, name):
            return "full", lvl, None
    for pat, lvl in EMIT_BRIGHT:
        if re.search(pat, name):
            return "bright", lvl, None
    if EMIT_PAIR_TOKEN.search(name):
        for alt in ("", "_off", "_inactive"):
            cand = EMIT_PAIR_TOKEN.sub(alt, name, count=1)
            if cand != name and cand in names:
                return "pair", 0.35 if EMIT_PAIR_WEAK.search(name) else 0.85, cand
    return "", 0.0, None


# ---------------------------------------------------------------- image helpers (periodic per frame)

def up(a):
    return np.repeat(np.repeat(a, K, axis=0), K, axis=1)


def blur(a, r=1):
    out = np.zeros_like(a, dtype=float)
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            out += np.roll(a, (dy, dx), axis=(0, 1))
    return out / (2 * r + 1) ** 2


def inset_distance(mask, cap):
    """Erosion steps each pixel survives, normalised to (0, 1]; 0 outside mask."""
    cur = mask.copy()
    dist = np.zeros(mask.shape)
    for _ in range(cap):
        cur = cur & np.roll(cur, 1, 0) & np.roll(cur, -1, 0) & np.roll(cur, 1, 1) & np.roll(cur, -1, 1)
        dist += cur
    return np.where(mask, dist + 1, 0) / (cap + 1)


def quantize(a, levels):
    return np.round(np.clip(a, 0, 1) * (levels - 1)) / (levels - 1)


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0, 1)
    return t * t * (3 - 2 * t)


def lum_raw(rgb):
    return rgb.astype(float) @ np.array([0.299, 0.587, 0.114]) / 255.0


def lum_norm(rgb, opaque):
    l = lum_raw(rgb)
    v = l[opaque] if opaque.any() else l.ravel()
    lo, hi = v.min(), v.max()
    return np.clip((l - lo) / max(hi - lo, 0.15), 0, 1)


def saturation(rgb):
    rgb = rgb.astype(float)
    mx = rgb.max(-1)
    return np.where(mx > 0, (mx - rgb.min(-1)) / np.maximum(mx, 1), 0)


def normals_from_height(h, strength):
    """Periodic Sobel -> unit normals (nx, ny_opengl, nz); OpenGL = Y+ (green up)."""
    r = lambda dy, dx: np.roll(h, (dy, dx), axis=(0, 1))  # r(0,-1)[y,x] == h[y,x+1]
    gx = (r(1, -1) + 2 * r(0, -1) + r(-1, -1) - r(1, 1) - 2 * r(0, 1) - r(-1, 1)) / 8.0
    grow = (r(-1, 1) + 2 * r(-1, 0) + r(-1, -1) - r(1, 1) - 2 * r(1, 0) - r(1, -1)) / 8.0
    nx = -strength * gx
    ny = strength * grow
    ln = np.sqrt(nx * nx + ny * ny + 1)
    return nx / ln, ny / ln, 1 / ln


def to_u8(a):
    return np.clip(np.round(a), 0, 255).astype(np.uint8)


def save(arr, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.ascontiguousarray(arr)).save(path, optimize=True)


# ---------------------------------------------------------------- per-frame material evaluation

def raised_mask(mat, rgb16, L16, op16):
    v = rgb16.shape[0]
    if mat.style == "struct":
        return L16 >= mat.thr
    if mat.style == "sat":
        return saturation(rgb16) > 0.35
    if mat.style == "frame":
        m = np.ones(rgb16.shape[:2], bool)
        m[0, :] = m[-1, :] = m[:, 0] = m[:, -1] = False
        return m
    if mat.style == "planks":
        seam = L16.mean(1) < 0.35
        if 2 <= seam.sum() <= v // 2:
            return ~np.repeat(seam[:, None], rgb16.shape[1], 1)
    return np.ones(rgb16.shape[:2], bool)


def evaluate(name, mat, rgba16, ctx):
    """rgba16: one frame (h, w, 4) at vanilla size. Returns per-pixel maps at output size."""
    rgb16, a16 = rgba16[..., :3], rgba16[..., 3]
    op16 = a16 > 0
    L16 = lum_norm(rgb16, op16)
    L, op = up(L16), up(op16)
    shape = L.shape

    if mat.style == "ore":
        base_rgb = ctx["ore_base"]
        if base_rgb is not None:
            # a speck is any pixel whose colour is not in the host stone's palette
            # (per-pixel diff vs. the stone texture over-detects: ore textures re-arrange the stone pixels)
            pal = np.unique(base_rgb.reshape(-1, 3).astype(int), axis=0)
            d = np.abs(rgb16[:, :, None, :].astype(int) - pal[None, None]).sum(-1).min(-1)
            speck16 = d > 12
        else:
            speck16 = L16 > 0.6
        mineral = next((m for m in ORE_MINERALS if m in name), None)
        f0_or_id, speck_rough = ORE_MINERALS.get(mineral, (30, 0.35))
        speck = up(speck16)
        height = STONE.top + STONE.detail * (L - 0.5)
        height = np.where(speck, 0.80 + 0.12 * inset_distance(speck, 1) + 0.05 * (L - 0.5), height)
        rough = np.where(speck, speck_rough, STONE.rough + STONE.rough_var * (1 - L))
        f0 = np.where(speck, f0_or_id, 10)
        metal = speck & (f0_or_id >= 230)
        blue = np.where(speck, 0, STONE.blue)
        strength = 2.4
        ore_glow = ORE_GLOW.get(mineral, 0.0) * speck * (0.8 + 0.2 * L)
        if mineral in ("diamond", "emerald"):  # requested: these two glow at the labPBR maximum
            ore_glow = 1.0 * speck
    else:
        raised = up(raised_mask(mat, rgb16, L16, op16)) & op
        bevel = inset_distance(raised, mat.cap)
        height = np.where(raised, mat.low + (mat.top - mat.low) * (0.5 + 0.5 * bevel) + mat.detail * (L - 0.5),
                          mat.low)
        rough = np.where(raised, mat.rough + mat.rough_var * (1 - L), mat.rough_gap)
        blue = np.where(raised, mat.blue, mat.blue if mat.blue_gap < 0 else mat.blue_gap)
        if mat.metal == "all":
            metal = op.copy()
        elif mat.metal == "grey":
            metal = up(saturation(rgb16) < 0.18) & op
        elif mat.metal == "copper":
            c = rgb16.astype(int)
            metal = up((c[..., 0] > c[..., 1]) & (c[..., 0] - c[..., 2] > 40)) & op
            rough = np.where(metal, rough, 0.55)  # patina is matte
        else:
            metal = np.zeros(shape, bool)
        if mat.metal and mat.metal_rough >= 0:
            rough = np.where(metal, mat.metal_rough, rough)
        f0 = np.where(metal, mat.metal_id, min(mat.f0, 229))
        strength = mat.strength

    height = np.clip(height, 0, 1)
    if not op.all() and op.any():  # cutout: flatten transparent area so silhouettes get no fake rims
        height = np.where(op, height, height[op].mean())
    height = quantize(height, 32)

    # emission
    mode, level, partner = ctx["emit"]
    e = ore_glow if mat.style == "ore" else np.zeros(shape)
    if mode == "full":
        e = level * (0.45 + 0.55 * L)
    elif mode == "bright":
        e = level * smoothstep(0.55, 0.90, L)
    elif mode == "palette":
        base = ctx["pair_rgb"]
        pal = np.unique(base.reshape(-1, 3).astype(int), axis=0)
        new = np.abs(rgb16[:, :, None, :].astype(int) - pal[None, None]).sum(-1).min(-1) > 12
        vmax = up(rgb16.max(-1) / 255.0)
        # Complementary multiplies emission by the pixel's own colour, and the tears are dark purple,
        # so every tear pixel gets the maximum value (254) to show as much glow as labPBR allows.
        e = level * up(new)
    elif mode == "pair":
        base = ctx["pair_rgb"]
        if base is not None and base.shape == rgb16.shape:
            diff = up(np.abs(rgb16.astype(int) - base.astype(int)).sum(-1) > 30)
            e = level * diff * (0.4 + 0.6 * L)
        else:
            e = level * smoothstep(0.55, 0.90, L)
    e = np.where(op, e, 0)

    return dict(height=height, rough=quantize(np.clip(rough, 0, 1), 32), metal=metal, f0=f0,
                blue=np.clip(blue, 0, 255), emission=e, strength=strength, opaque=op)


# ---------------------------------------------------------------- albedo tweaks (only where requested)

def brighten_new_colours(src, base):
    """Brighten pixels whose colour is not in `base`'s palette (crying obsidian tears), keeping hue.
    HSV value v -> 0.65 + 0.35 v, i.e. the darkest tear (43,1,120) becomes (74,2,207)."""
    out = src.copy()
    rgb = src[..., :3].astype(float)
    pal = np.unique(base[..., :3].reshape(-1, 3).astype(int), axis=0)
    new = np.abs(rgb[:, :, None, :].astype(int) - pal[None, None]).sum(-1).min(-1) > 12
    v = rgb.max(-1) / 255.0
    scale = np.where(v > 0, (0.65 + 0.35 * v) / np.maximum(v, 1e-6), 1.0)
    out[..., :3] = np.where(new[..., None], np.clip(np.round(rgb * scale[..., None]), 0, 255), rgb).astype(np.uint8)
    return out


# ---------------------------------------------------------------- build

def next_version(install_dir):
    best = 0
    for f in Path(install_dir).glob(f"{PACK_NAME}*.zip"):
        m = re.fullmatch(rf"{PACK_NAME}(?:v(\d+))?\.zip", f.name)
        if m:
            best = max(best, int(m.group(1) or 1))
    return best + 1


def build(jar, pack_normal, install_dir, write_source):
    version = next_version(install_dir) if install_dir else 0
    src_dir, pack_dir, prev_dir = ROOT / "source", ROOT / "pack" / PACK_NAME, ROOT / "preview"
    for d in ([pack_dir, src_dir] if write_source else [pack_dir]):
        if d.exists():
            shutil.rmtree(d)
    tex_dir = pack_dir / BLOCK_DIR
    tex_dir.mkdir(parents=True)
    prev_dir.mkdir(parents=True, exist_ok=True)

    enc = lambda v: to_u8((v * 0.5 + 0.5) * 255)
    j = zipfile.ZipFile(jar)
    listing = set(j.namelist())
    names = sorted(n[len(BLOCK_DIR):-4] for n in listing
                   if n.startswith(BLOCK_DIR) and n.endswith(".png") and "/" not in n[len(BLOCK_DIR):])
    name_set = set(names)
    cache = {}

    def rgba(n):
        if n not in cache:
            cache[n] = np.asarray(Image.open(io.BytesIO(j.read(f"{BLOCK_DIR}{n}.png"))).convert("RGBA"))
        return cache[n]

    report, samples, n_emit, n_skip = [], {}, 0, 0
    for name in names:
        if SKIP.match(name):
            n_skip += 1
            continue
        src = rgba(name)
        meta_path = f"{BLOCK_DIR}{name}.png.mcmeta"
        meta = json.loads(j.read(meta_path)) if meta_path in listing else None
        h, w = src.shape[:2]
        frames = h // w if (meta and "animation" in meta and h > w and h % w == 0) else 1
        fh = h // frames

        rule, mat = resolve_mat(name)
        emit = resolve_emission(name, name_set)
        ore_base = None
        if mat.style == "ore":
            base = "deepslate" if name.startswith("deepslate_") else "netherrack" if name.startswith("nether_") \
                else "stone"
            b = rgba(base)
            ore_base = b[:fh, :w, :3] if b.shape[1] == w and b.shape[0] >= fh else None
        pair_rgb = None
        if emit[0] in ("pair", "palette"):
            p = rgba(emit[2])
            pair_rgb = p[:fh, :w, :3] if p.shape[1] == w and p.shape[0] >= fh else None
        ctx = dict(ore_base=ore_base, emit=emit, pair_rgb=pair_rgb)

        if name == "crying_obsidian" and "obsidian" in name_set:
            src = brighten_new_colours(src, rgba("obsidian"))
        parts = [evaluate(name, mat, src[i * fh:(i + 1) * fh], ctx) for i in range(frames)]
        cat = lambda k: np.concatenate([p[k] for p in parts], 0)
        height, rough, metal, f0, blue, emission, op = (cat(k) for k in
                                                         ("height", "rough", "metal", "f0", "blue", "emission",
                                                          "opaque"))
        # normals / AO per frame so nothing bleeds between animation frames
        nx, ny, nz, ao = [], [], [], []
        for p in parts:
            a, b, c = normals_from_height(p["height"], p["strength"])
            nx.append(a), ny.append(b), nz.append(c)
            ao.append(np.clip(1.0 - 1.2 * np.clip(blur(p["height"], 2) - p["height"], 0, None), 0.75, 1.0))
        nx, ny, nz, ao = (np.concatenate(x, 0) for x in (nx, ny, nz, ao))
        nx, ny, nz = (np.where(op, v, d) for v, d in ((nx, 0.0), (ny, 0.0), (nz, 1.0)))

        albedo = up(src)
        has_alpha = (src[..., 3] < 255).any()
        albedo_out = albedo if has_alpha else albedo[..., :3]
        normal_gl = np.dstack([enc(nx), enc(ny), enc(nz)])
        ny_pack = ny if pack_normal == "opengl" else -ny
        n_rgba = np.dstack([enc(nx), enc(ny_pack), to_u8(ao * 255), to_u8(96 + 159 * height)])
        emit_a = np.where(emission > 0.004, to_u8(emission * 254), 255).astype(np.uint8)
        # Smoothness is capped at 250: at exactly 255 Complementary's reflection LOD evaluates
        # log2(1 - smoothness^2) = log2(0), which renders those pixels black (seen on diamond ore specks
        # and crying obsidian tears in v13). 250 gives practically the same reflection strength.
        smooth_u8 = np.minimum(to_u8((1 - rough) * 255), SMOOTH_MAX)
        s_rgba = np.dstack([smooth_u8, f0.astype(np.uint8), to_u8(blue), emit_a])
        n_emit += bool((emit_a < 255).any())

        save(albedo_out, tex_dir / f"{name}.png")
        save(n_rgba, tex_dir / f"{name}_n.png")
        save(s_rgba, tex_dir / f"{name}_s.png")
        if meta is not None:
            (tex_dir / f"{name}.png.mcmeta").write_bytes(j.read(meta_path))
            if "animation" in meta:
                anim = json.dumps({"animation": meta["animation"]}, indent=2)
                (tex_dir / f"{name}_n.png.mcmeta").write_text(anim, encoding="utf-8")
                (tex_dir / f"{name}_s.png.mcmeta").write_text(anim, encoding="utf-8")

        if write_source:
            d = src_dir / name
            save(albedo_out, d / f"{name}_albedo.png")
            save(to_u8(rough * 255), d / f"{name}_roughness.png")
            save(to_u8(metal * 255.0), d / f"{name}_metallic.png")
            save(normal_gl, d / f"{name}_normal_opengl.png")
            save(to_u8(height * 255), d / f"{name}_height.png")

        report.append(dict(texture=name, rule=rule, style=mat.style, frames=frames,
                           metal=int(metal.any()), emission=emit[0] or "-", emit_partner=emit[2] or "",
                           size=f"{albedo.shape[1]}x{albedo.shape[0]}"))
        samples[name] = (albedo[: fh * K], nx[: fh * K], ny[: fh * K], nz[: fh * K], emission[: fh * K])

    with open(ROOT / "pack" / "material_report.csv", "w", newline="", encoding="utf-8") as f:
        wri = csv.DictWriter(f, fieldnames=list(report[0]))
        wri.writeheader()
        wri.writerows(report)

    write_previews(samples, prev_dir)

    label = f"v{version}" if version else "dev"
    mcmeta = {"pack": {
        "description": f"LabPBR {label} - vanilla look, 32x PBR, {len(report)} block textures ({pack_normal} normals)",
        # albedo is copied from the 1.21.11 jar, so only claim that version (resource pack format 75).
        # Formats >= 65 must not carry pack_format / supported_formats.
        "min_format": 75, "max_format": 75}}
    (pack_dir / "pack.mcmeta").write_text(json.dumps(mcmeta, indent=2) + "\n", encoding="utf-8")
    icon = np.zeros((64, 64, 3), np.uint8)
    for i, n in enumerate(["stone", "oak_planks", "gold_block", "diamond_block"]):
        icon[(i // 2) * 32:(i // 2) * 32 + 32, (i % 2) * 32:(i % 2) * 32 + 32] = samples[n][0][..., :3]
    save(up(icon), pack_dir / "pack.png")

    zip_path = ROOT / "pack" / f"{PACK_NAME}{'v' + str(version) if version else '_dev'}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(pack_dir.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(pack_dir).as_posix())
    print(f"textures: {len(report)} processed, {n_skip} left vanilla, {n_emit} emissive")
    print(f"zip:      {zip_path} ({zip_path.stat().st_size / 1e6:.1f} MB)")
    if install_dir:
        dest = Path(install_dir) / zip_path.name
        if dest.exists():
            raise SystemExit(f"refusing to overwrite {dest}")
        shutil.copy2(zip_path, dest)
        print(f"installed: {dest}")
    print(f"normals in _n.png: {pack_normal}")


def write_previews(samples, prev_dir):
    """Lambert-shaded 2x2 tiles (light from upper left) on grey, plus emission masks. Preview only."""
    l = np.array([-0.5, 0.5, 0.7])
    l /= np.linalg.norm(l)
    show = ["stone", "cobblestone", "deepslate", "andesite", "granite", "tuff", "stone_bricks", "deepslate_tiles",
            "mud_bricks", "nether_bricks", "bricks", "sandstone", "oak_planks", "spruce_planks", "cherry_planks",
            "bamboo_planks", "oak_log", "birch_log", "dirt", "gravel", "sand", "grass_block_top", "oak_leaves",
            "iron_ore", "deepslate_diamond_ore", "nether_gold_ore", "iron_block", "gold_block", "copper_block",
            "weathered_copper", "netherite_block", "diamond_block", "emerald_block", "lapis_block", "quartz_block_side",
            "amethyst_block", "white_concrete", "red_wool", "glass", "glowstone", "lava_still", "furnace_front_on",
            "torch", "jack_o_lantern", "redstone_lamp_on", "sea_lantern", "magma", "shroomlight"]
    tiles, emits = [], []
    for n in show:
        if n not in samples:
            continue
        alb, nx, ny, nz, e = samples[n]
        alb = alb.astype(float)
        a = alb[..., 3:4] / 255 if alb.shape[-1] == 4 else 1.0
        d = np.clip(nx * l[0] + ny * l[1] + nz * l[2], 0, 1)
        lit = alb[..., :3] * (0.35 + 0.75 * d)[..., None]
        lit = lit * a + 60 * (1 - a)
        t = np.tile(to_u8(lit), (2, 2, 1))
        tiles.append(np.repeat(np.repeat(t, 2, 0), 2, 1)[:128, :128])
        emits.append(np.repeat(np.repeat(np.tile(to_u8(e * 255), (2, 2)), 2, 0), 2, 1)[:128, :128])
    cols = 8
    pad = lambda arr, fill: np.pad(arr, ((3, 3), (3, 3)) + (((0, 0),) if arr.ndim == 3 else ()),
                                   constant_values=fill)
    rows = []
    for i in range(0, len(tiles), cols):
        row = [pad(t, 30) for t in tiles[i:i + cols]]
        while len(row) < cols:
            row.append(np.full_like(row[0], 30))
        rows.append(np.hstack(row))
    save(np.vstack(rows), prev_dir / "full_shaded_sample.png")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--jar", default=DEFAULT_JAR, help="Minecraft client jar to read vanilla textures from")
    ap.add_argument("--install", nargs="?", const=DEFAULT_INSTALL, default=None,
                    help="copy the versioned zip into this resourcepacks dir (default: the 1.21.11-Fabric instance)")
    ap.add_argument("--pack-normal", choices=["opengl", "directx"], default="opengl")
    ap.add_argument("--no-source", action="store_true", help="skip writing separate maps to source/")
    a = ap.parse_args()
    build(a.jar, a.pack_normal, a.install, not a.no_source)
