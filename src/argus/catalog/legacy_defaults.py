"""Compatibility defaults for pre-M13 catalogs.

M13 catalog mode resolves materials and props from semantic roles. These
records remain isolated here solely so older seed-42 worlds can reproduce the
M7--M12 catalog contract while the generator stays free of concrete asset IDs.
"""

VEGETATION = {
    "conifer": ("polyhaven_fir_tree_01", "polyhaven_fir_sapling_medium", "polyhaven_pine_sapling_small"),
    "broadleaf": ("polyhaven_jacaranda_tree", "polyhaven_shrub_01", "polyhaven_shrub_02", "polyhaven_shrub_03", "polyhaven_shrub_04"),
    "riparian": ("polyhaven_jacaranda_tree", "polyhaven_shrub_01", "polyhaven_shrub_02", "polyhaven_shrub_03", "polyhaven_shrub_04"),
    "shrub": ("polyhaven_shrub_01", "polyhaven_shrub_02", "polyhaven_shrub_03", "polyhaven_shrub_04"),
    "grass": ("polyhaven_grass_medium_01", "polyhaven_grass_bermuda_01"),
    "rock": ("polyhaven_boulder_01", "polyhaven_namaqualand_boulder_06", "polyhaven_rock_07"),
    "scree": ("polyhaven_rock_07", "polyhaven_boulder_01"),
    "pebble": ("polyhaven_rock_07",),
    "stump": ("polyhaven_tree_stump_01", "polyhaven_tree_stump_02"),
}

MUNICIPAL = {
    "street_lamp": ("polyhaven_street_lamp_01", "polyhaven_street_lamp_02"),
    "barrier": ("polyhaven_concrete_road_barrier", "polyhaven_concrete_road_barrier_02"),
    "hydrant": ("polyhaven_fire_hydrant",),
    "bench": ("polyhaven_wooden_picnic_table",),
    "table": ("polyhaven_outdoor_table_chair_set_01",),
    "barrel": ("polyhaven_barrel_02",),
}

PBR = {
    "asphalt": "polyhaven_asphalt_01",
    "concrete": "polyhaven_brushed_concrete_03",
    "building": "polyhaven_brick_wall_001",
    "grass": "polyhaven_leafy_grass",
    "wall_lime": "polyhaven_blue_plaster_weathered",
    "wall_ochre": "polyhaven_brick_wall_001",
    "wall_sand": "polyhaven_painted_plaster_wall",
    "wall_clay": "polyhaven_clay_plaster",
    "wall_ash": "polyhaven_brick_wall_003",
    "wall_chalk": "polyhaven_white_plaster_02",
    "roof_brick": "polyhaven_brick_floor_003",
    "roof_slate": "polyhaven_brick_floor_04",
    "roof_terracotta": "polyhaven_brick_floor_02",
    "roof_pewter": "polyhaven_brushed_concrete_03",
    "roof_flat": "polyhaven_brushed_concrete_03",
    "yard_stone": "polyhaven_brick_pavement",
    "plaza_stone": "polyhaven_brick_pavement_02",
}

M11_PBR_OVERRIDES = {
    "facade_plinth": PBR["concrete"],
    "door_wood": "polyhaven_wood_table_001",
    "bay_asphalt": PBR["asphalt"],
    "marking": PBR["asphalt"],
    "bench_wood": "polyhaven_wood_table_001",
}

HDRI = "polyhaven_autumn_road"
_TERRAIN_SPLAT_PBR = (
    "polyhaven_leafy_grass", "polyhaven_brown_mud_leaves_01",
    "polyhaven_clay_floor_001", "polyhaven_brown_mud_rocks_01",
)

M11_AIRCON_ID = "polyhaven_exterior_aircon_unit"
M11_ATTACHMENT_IDS = frozenset((M11_AIRCON_ID, "polyhaven_security_camera_01"))
