import os
import sys
import bpy
import json
import time as _time
from typing import List, Dict, Optional
from bpy.types import Armature
from mathutils import Quaternion, Euler, Vector

# Add script directory to path
directory, filename = os.path.split(os.path.abspath(bpy.context.space_data.text.filepath))
if directory not in sys.path:
    sys.path.append(directory)

from br.br_anm import *
from br.br_camera import Camera
from br.br_lightdirc import LightDirc
from br.br_lightpoint import LightPoint
from br.br_ambient import Ambient
from common.bone_props import *
from common.armature_props import *
from common.coordinate_converter import *
from common.helpers import *
from common.light_props import *
from common.camera_props import *

# Config
is_looped = False
export_materials = True
export_cam = False
export_direct_light = False
anm_chunk_path = ""
export_uv2 = False
export_uv3 = False
fps_fix = True

# Small missing helpers (prevent NameError)
def camera_exists() -> bool:
    """Return True if the scene camera exists and has animation action."""
    cam = bpy.context.scene.camera
    return bool(cam and getattr(cam, "animation_data", None) and getattr(cam.animation_data, "action", None))


def light_exists() -> bool:
    """Return True if any supported light exists (SUN/POINT/AREA)."""
    try:
        lights = get_lights()
        return any(l.get("type") in ("SUN", "POINT", "AREA") for l in lights)
    except Exception:
        return False

# chain_list fallback (original code referenced this; define as passthrough)
def chain_list(values):
    # If original functionality is different, replace here.
    return values

# Safe timed decorator — no bpy calls inside
def timed(func):
    def wrapper(*args, **kwargs):
        t0 = _time.perf_counter()
        result = func(*args, **kwargs)
        elapsed = _time.perf_counter() - t0
        try:
            print(f"{func.__name__} exported in {elapsed:.3f} seconds")
        except Exception:
            pass
        return result
    return wrapper

# Armature discovery
def get_anm_armatures() -> List[bpy.types.Object]:
    arms = []
    for obj in bpy.context.selected_objects:
        if obj.type == 'ARMATURE' and obj.animation_data and obj.animation_data.action:
            arms.append(obj)
    return arms

class AnmArmature:
    def __init__(self, obj: bpy.types.Object):
        self.obj = obj
        self.name = obj.name
        self.armature = obj
        self.action = obj.animation_data.action if obj.animation_data else None
        self.bones = [b.name for b in obj.data.bones]
        self.materials = getattr(obj, 'anm_materials', [])
        self.models = getattr(obj, 'anm_models', [])
        self.chunk_path = getattr(obj, 'chunk_path', '')

animated_armatures = list(map(lambda x: AnmArmature(x), get_anm_armatures()))

# Mapping helpers
def make_mapping_reference(types=False) -> List[str]:
    out = []
    out_types = []
    if types:
        for aa in animated_armatures:
            bones = [b + 'nuccChunkCoord' for b in aa.bones]
            materials = [m + 'nuccChunkMaterial' for m in aa.materials]
            models = [mo + 'nuccChunkModel' for mo in aa.models]
            if not aa.models:
                out_types.extend([aa.bones[0] + 'nuccChunkClump', *bones, *materials])
            else:
                out_types.extend([aa.models[0] + 'nuccChunkClump', *bones, *materials, *models])
        return out_types
    else:
        for aa in animated_armatures:
            if not aa.models:
                out.extend([aa.bones[0], *aa.bones, *aa.materials])
            else:
                out.extend([aa.models[0], *aa.bones, *aa.materials])
        return out

extra_mapping_reference = make_mapping_reference()
extra_mapping_reference_types = make_mapping_reference(types=True)

# Clump/coord builders (kept simple and robust)
def make_clump(armature: AnmArmature, clump_index: int) -> Clump:
    bones = [b + 'nuccChunkCoord' for b in armature.bones]
    materials = [m + 'nuccChunkMaterial' for m in armature.materials]
    bone_material_map = [*bones, *materials]
    bone_material_indices = []
    for name in bone_material_map:
        if name in extra_mapping_reference_types:
            bone_material_indices.append(extra_mapping_reference_types.index(name))
        else:
            bone_material_indices.append(0)
    model_indices = []
    for m in armature.models:
        tag = m + 'nuccChunkModel'
        model_indices.append(extra_mapping_reference_types.index(tag) if tag in extra_mapping_reference_types else 0)
    return Clump(clump_index, len(bone_material_indices), len(model_indices), bone_material_indices, model_indices)

def make_clumps() -> List[Clump]:
    clumps = []
    for aa in animated_armatures:
        if not aa.models and aa.bones:
            tag = aa.bones[0] + 'nuccChunkClump'
            idx = extra_mapping_reference_types.index(tag) if tag in extra_mapping_reference_types else 0
        elif aa.models:
            tag = aa.models[0] + 'nuccChunkClump'
            idx = extra_mapping_reference_types.index(tag) if tag in extra_mapping_reference_types else 0
        else:
            idx = 0
        clumps.append(make_clump(aa, idx))
    return clumps

def make_coord_parent() -> CoordParent:
    coords = []
    obj_list = get_anm_armatures()
    names = [o.name for o in obj_list]
    for idx, aa in enumerate(animated_armatures):
        children = [b for b in aa.armature.data.bones if b.parent]
        for bone in children:
            parent_idx = aa.bones.index(bone.parent.name) if bone.parent.name in aa.bones else 0
            child_idx = aa.bones.index(bone.name) if bone.name in aa.bones else 0
            coords.extend([AnmCoord(idx, parent_idx), AnmCoord(idx, child_idx)])
        # constraints: Child Of
        for bone in aa.armature.data.bones:
            pb = aa.armature.pose.bones.get(bone.name)
            if not pb:
                continue
            for c in pb.constraints:
                if c.type == 'CHILD_OF' and c.target and c.subtarget:
                    try:
                        parent_clump = names.index(c.target.name)
                        parent = AnmCoord(parent_clump, animated_armatures[parent_clump].bones.index(c.subtarget))
                        child = AnmCoord(idx, aa.bones.index(bone.name))
                        coords.extend([parent, child])
                    except Exception:
                        pass
    return CoordParent(coords)

# Curve helper
def add_curve(curve_format: AnmCurveFormat, curve_index: int, curve_size: int, frame_count: int, values, curve_headers: List, curves: List):
    curves.append(Curve(curve_format, values))
    curve_headers.append(CurveHeader(curve_index, curve_format.value, frame_count, curve_size))

# Light / camera entries (minor robustness fixes)
def make_entry_light(light_index: int) -> Entry:
    curve_headers = []
    curves = []
    cam_index = 1 if export_cam else 0
    light = get_lights()[light_index]
    light_type = light['type']
    light_values = {
        'color': [[v * 255 for v in sub] for sub in light['color']],
        'strength': convert_light_values('light_strength', light['strength']),
        'position': convert_light_values('light_pos', light['matrix_world']),
        'rotation': convert_light_values('light_rot', light['matrix_world_rotation']),
    }
    def add_k(key, fmt, idx, mod=None):
        vals = light_values.get(key, [])
        if mod:
            vals = mod(vals)
        if not vals:
            return
        add_curve(fmt, idx, 24, len(vals), vals, curve_headers, curves)
    if light_type == 'POINT':
        add_k('color', AnmCurveFormat.BYTE3, 0, chain_list)
        add_k('strength', AnmCurveFormat.FLOAT1ALT, 1)
        add_k('position', AnmCurveFormat.INT1_FLOAT3, 2)
        entry_fmt = EntryFormat.LIGHTPOINT
    elif light_type == 'SUN':
        add_k('color', AnmCurveFormat.BYTE3, 0, chain_list)
        add_k('strength', AnmCurveFormat.FLOAT1ALT, 1)
        add_k('rotation', AnmCurveFormat.SHORT4, 2)
        entry_fmt = EntryFormat.LIGHTDIRECTION
    elif light_type == 'AREA':
        add_k('color', AnmCurveFormat.BYTE3, 0, chain_list)
        add_k('strength', AnmCurveFormat.FLOAT1ALT, 1)
        entry_fmt = EntryFormat.AMBIENT
    else:
        raise ValueError(f"Unsupported light type: {light_type}")
    return Entry(-1, light_index + cam_index, entry_fmt.value, len(curve_headers), curve_headers, curves)

def make_entry_camera() -> Entry:
    curve_headers = []
    curves = []
    camera = get_camera()
    camera_values = {
        'position': convert_camera_values('camera_pos', camera['matrix_world']),
        'rotation': convert_camera_values('camera_rot', camera['matrix_world_rotation']),
        'FOV': convert_camera_values('camera_FOV', camera['FOV'])
    }
    def add_k(key, fmt, idx, vals, keyframe_needed=False):
        if not vals:
            return
        if keyframe_needed:
            kd = {i * 100: v for i, v in enumerate(vals)}
            kd[-1] = vals[-1]
            add_curve(fmt, idx, 24, len(kd), kd, curve_headers, curves)
        else:
            add_curve(fmt, idx, 24, len(vals), vals, curve_headers, curves)
    # call add_k correctly for each camera component
    for i, (k, v) in enumerate(camera_values.items()):
        if k == 'position':
            add_k('position', AnmCurveFormat.INT1_FLOAT3, i, v, keyframe_needed=len(v) > 1)
        elif k == 'rotation':
            fmt = AnmCurveFormat.FLOAT3ALT if len(v) < 2 else AnmCurveFormat.SHORT4
            add_k('rotation', fmt, i, v)
        elif k == 'FOV':
            add_k('FOV', AnmCurveFormat.INT1_FLOAT1, i, v, keyframe_needed=len(v) > 1)
    return Entry(-1, 0, EntryFormat.CAMERA.value, len(curve_headers), curve_headers, curves)

# Helper: sample channels safely
def _sample_channels_safe(channels: List[bpy.types.FCurve], frames: List[int], required_count: int, default_value=0.0):
    sampled = []
    for i in range(required_count):
        if i < len(channels) and frames:
            sampled.append([channels[i].evaluate(f) for f in frames])
        else:
            sampled.append([default_value for _ in frames])
    return sampled

# Bone fcurve helpers
def find_fcurves_for_bone(action: bpy.types.Action, bone_name: str) -> List[bpy.types.FCurve]:
    if not action:
        return []
    # match any fcurve that references pose.bones[...] with this bone name
    out = []
    for fc in action.fcurves:
        dp = fc.data_path
        if 'pose.bones' in dp and bone_name in dp:
            out.append(fc)
    return out

def safe_get_frames_from_fcurves(action: bpy.types.Action, curves: List[bpy.types.FCurve]) -> List[int]:
    keyframes = set()
    for c in curves:
        for kp in c.keyframe_points:
            keyframes.add(int(round(kp.co[0])))
    if not keyframes and action:
        s, e = action.frame_range
        return list(range(int(s), int(e) + 1))
    return sorted(keyframes)

def get_opacity_values(armature_obj: bpy.types.Object, bone_name: str, frames: List[int]) -> List[float]:
    pb = armature_obj.pose.bones.get(bone_name)
    if not pb:
        return [1.0] * len(frames)
    default = pb.get('opacity', 1.0)
    try:
        default = float(default)
    except Exception:
        default = 1.0
    default = max(0.0, min(1.0, default))
    fcurve = None
    anim = armature_obj.animation_data
    if anim and anim.action:
        # try common data_path shapes
        dp1 = f'pose.bones["{bone_name}"]["opacity"]'
        dp2 = f'pose.bones["{bone_name}"].opacity'
        fcurve = anim.action.fcurves.find(dp1) or anim.action.fcurves.find(dp2)
        if not fcurve:
            for fc in anim.action.fcurves:
                if 'pose.bones' in fc.data_path and bone_name in fc.data_path and 'opacity' in fc.data_path:
                    fcurve = fc
                    break
    vals = []
    for f in frames:
        if fcurve:
            try:
                v = float(fcurve.evaluate(f))
            except Exception:
                v = default
        else:
            v = default
        vals.append(max(0.0, min(1.0, v)))
    return vals

# Build entries
def make_entry_bone(armature_obj: bpy.types.Object, bone_name: str, clump_index: int, clump: Clump, parent_exist: bool = True) -> Entry:
    action = armature_obj.animation_data.action if armature_obj.animation_data else None
    curve_headers = []
    curves = []
    bone_material_indices = clump.bone_material_indices
    mat = get_edit_matrix(armature_obj, bone_name)
    loc, rot, sca = mat.decompose()
    fcurves = find_fcurves_for_bone(action, bone_name) if action else []
    loc_channels = [c for c in fcurves if c.data_path.endswith('location')]
    rot_channels = [c for c in fcurves if c.data_path.endswith('rotation_euler') or c.data_path.endswith('rotation_quaternion')]
    scale_channels = [c for c in fcurves if c.data_path.endswith('scale')]
    opacity_channels = [c for c in fcurves if 'opacity' in c.data_path]
    loc_frames = safe_get_frames_from_fcurves(action, loc_channels)
    rot_frames = safe_get_frames_from_fcurves(action, rot_channels)
    scale_frames = safe_get_frames_from_fcurves(action, scale_channels)
    opacity_frames = safe_get_frames_from_fcurves(action, opacity_channels)
    # location
    if loc_channels:
        loc_samples = _sample_channels_safe(loc_channels[:3], loc_frames, 3, default_value=0.0)
        vectors = list(map(lambda x, y, z: Vector((x, y, z)), *loc_samples)) if loc_frames else [Vector((0.0, 0.0, 0.0))]
        converted = convert_to_anm_values('location', vectors, loc, rot, sca)
        kdict = {}
        for i, v in enumerate(converted):
            f = loc_frames[i] if loc_frames else 0
            if fps_fix:
                kdict[f * 100] = v
                kdict[f * 100 + 50] = v
            else:
                kdict[f * 100] = v
        if not kdict:
            kdict = {0: converted[0] if converted else Vector((0,0,0))}
        kdict[-1] = list(kdict.values())[-1]
        add_curve(AnmCurveFormat.INT1_FLOAT3, 0, 12, len(kdict), kdict, curve_headers, curves)
    # rotation
    if rot_channels:
        if rot_channels[0].data_path.endswith('rotation_euler'):
            rot_samples = _sample_channels_safe(rot_channels[:3], rot_frames, 3, default_value=0.0)
            values = [Euler((-rot_samples[0][i], -rot_samples[1][i], -rot_samples[2][i])).to_quaternion() for i in range(len(rot_frames))] if rot_frames else [Quaternion((1,0,0,0))]
        else:
            rot_samples = _sample_channels_safe(rot_channels[:4], rot_frames, 4, default_value=0.0)
            values = [Quaternion((-rot_samples[0][i], -rot_samples[1][i], -rot_samples[2][i], -rot_samples[3][i])) for i in range(len(rot_frames))] if rot_frames else [Quaternion((1,0,0,0))]
        converted = convert_to_anm_values('rotation_quaternion_keyframe', values, loc, rot, sca)
        kdict = {}
        for i, v in enumerate(converted):
            f = rot_frames[i] if rot_frames else 0
            if fps_fix:
                kdict[f * 100] = v
                kdict[f * 100 + 50] = v
            else:
                kdict[f * 100] = v
        if not kdict:
            kdict = {0: converted[0] if converted else Quaternion((1,0,0,0))}
        kdict[-1] = list(kdict.values())[-1]
        add_curve(AnmCurveFormat.INT1_FLOAT4, 1, 12, len(kdict), kdict, curve_headers, curves)
    # scale
    if scale_channels:
        scale_samples = _sample_channels_safe(scale_channels[:3], scale_frames, 3, default_value=1.0)
        vectors = list(map(lambda x, y, z: Vector((x, y, z)), *scale_samples)) if scale_frames else [Vector((1,1,1))]
        converted = convert_to_anm_values('scale_keyframe', vectors, loc, rot, sca)
        kdict = {}
        for i, v in enumerate(converted):
            f = scale_frames[i] if scale_frames else 0
            if fps_fix:
                kdict[f * 100] = v
                kdict[f * 100 + 50] = v
            else:
                kdict[f * 100] = v
        if not kdict:
            kdict = {0: converted[0] if converted else Vector((1,1,1))}
        kdict[-1] = list(kdict.values())[-1]
        add_curve(AnmCurveFormat.INT1_FLOAT3, 2, 12, len(kdict), kdict, curve_headers, curves)
    # opacity
    if opacity_channels:
        opacity_samples = _sample_channels_safe(opacity_channels[:1], opacity_frames, 1, default_value=1.0)
        values = [float(v) for v in opacity_samples[0]] if opacity_frames else [get_opacity_values(armature_obj, bone_name, [0])[0]]
        kdict = {}
        for i, v in enumerate(values):
            f = opacity_frames[i] if opacity_frames else 0
            if fps_fix:
                kdict[f * 100] = v
                kdict[f * 100 + 50] = v
            else:
                kdict[f * 100] = v
        if not kdict:
            default = get_opacity_values(armature_obj, bone_name, [0])[0]
            kdict = {0: default}
        kdict[-1] = list(kdict.values())[-1]
        add_curve(AnmCurveFormat.INT1_FLOAT1, 3, 12, len(kdict), kdict, curve_headers, curves)
    else:
        default = get_opacity_values(armature_obj, bone_name, [0])[0]
        kdict = {0: default}
        if fps_fix:
            kdict[50] = default
        kdict[-1] = list(kdict.values())[-1]
        add_curve(AnmCurveFormat.FLOAT1, 3, 12, len(kdict), kdict, curve_headers, curves)
    try:
        coord_index = bone_material_indices.index(extra_mapping_reference_types.index(bone_name + 'nuccChunkCoord'))
    except Exception:
        coord_index = 0
    return Entry(clump_index, coord_index, EntryFormat.BONE.value, len(curve_headers), curve_headers, curves)

# Entries collector
def find_armature_by_name(name: str) -> Optional[bpy.types.Object]:
    o = bpy.data.objects.get(name)
    return o if o and o.type == 'ARMATURE' else None

def make_entries() -> List[Entry]:
    entries = []
    for aa in animated_armatures:
        arm_obj = find_armature_by_name(aa.name)
        if not arm_obj:
            continue
        helper = ArmatureHelper(arm_obj)
        anm_bones = helper.anm_bones()
        clump = make_clump(aa, animated_armatures.index(aa))
        for bone in anm_bones:
            entries.append(make_entry_bone(arm_obj, bone.name, animated_armatures.index(aa), clump, bool(bone.parent)))
        if export_materials:
            for m in aa.materials:
                entries.append(make_entry_material(m, animated_armatures.index(aa), clump))
    if camera_exists() and export_cam:
        entries.append(make_entry_camera())
    if light_exists() and export_direct_light:
        for i, l in enumerate(get_lights()):
            if l['type'] in ('SUN','POINT','AREA'):
                entries.append(make_entry_light(i))
    return entries

# Frame length computation
def compute_frame_length() -> int:
    lengths = []
    for aa in animated_armatures:
        act = aa.action
        if act:
            s, e = act.frame_range
            lengths.append(int(e - s + 1))
    if lengths:
        return max(lengths)
    scene = bpy.context.scene
    return int(scene.frame_end - scene.frame_start + 1)

@timed
def make_anm() -> bytearray:
    clumps = make_clumps()
    entries = make_entries()
    coord_parent = make_coord_parent()
    entry_count = len(entries)
    clump_count = len(clumps)
    coord_count = len(coord_parent.anm_coords) // 2
    other_entry_count = 0
    if camera_exists() and export_cam:
        other_entry_count += 1
    if light_exists() and export_direct_light:
        for l in get_lights():
            if l['type'] in ('SUN','POINT','AREA'):
                other_entry_count += 1
    frame_length = compute_frame_length()
    anm = Anm(frame_length, 1, entry_count, is_looped, clump_count, other_entry_count, coord_count, clumps, coord_parent, entries)
    with BinaryReader(endianness=Endian.BIG) as anm_writer:
        anm_writer.write_struct(anm)
        return anm_writer.buffer()

# Write helpers
def write_buffers():
    export_path = os.path.join(directory, 'Exported Animations')
    if not animated_armatures:
        print('No animated armatures - aborting')
        return
    action_name = animated_armatures[0].action.name if animated_armatures[0].action else 'action'
    anm_path = os.path.join(export_path, f'[000] {action_name} (nuccChunkAnm)')
    os.makedirs(anm_path, exist_ok=True)
    with open(os.path.join(anm_path, f'{action_name}.anm'), 'wb+') as fh:
        fh.write(make_anm())
    if camera_exists() and export_cam:
        with open(os.path.join(anm_path, 'camera01.camera'), 'wb+') as fh:
            fh.write(make_camera())
    if light_exists() and export_direct_light:
        light_types = {'SUN': ('.lightdirc', make_lightdirc), 'POINT': ('.lightpoint', make_lightpoint), 'AREA': ('.ambient', make_ambient)}
        for i, l in enumerate(get_lights()):
            if l['type'] in light_types:
                name = l['name'] + str(i+1).zfill(2)
                with open(os.path.join(anm_path, name + light_types[l['type'][0]]), 'wb+') as fh:
                    fh.write(light_types[l['type']][1]())

def write_json():
    chunk_maps = [{"Name": "", "Type": "nuccChunkNull", "Path": ""}]
    chunk_references = []
    chunks = []
    if camera_exists() and export_cam:
        cam_path = animated_armatures[0].chunk_path
        cam_chunk = make_chunk_dict(cam_path, 'camera01', 'nuccChunkCamera', reference=False, file=False)
        chunk_maps.append(cam_chunk)
        chunks.append(make_chunk_dict(cam_path, 'camera01', 'nuccChunkCamera', reference=False, file=True))
    if light_exists() and export_direct_light:
        for i, l in enumerate(get_lights()):
            if l['type'] == 'POINT':
                chunk_maps.append(make_chunk_dict(animated_armatures[0].chunk_path, l['name'] + str(i+1).zfill(2), 'nuccChunkLightPoint', reference=False, file=False))
                chunks.append(make_chunk_dict(animated_armatures[0].chunk_path, l['name'] + str(i+1).zfill(2), 'nuccChunkLightPoint', reference=False, file=True))
            if l['type'] == 'SUN':
                chunk_maps.append(make_chunk_dict(animated_armatures[0].chunk_path, l['name'] + str(i+1).zfill(2), 'nuccChunkLightDirc', reference=False, file=False))
                chunks.append(make_chunk_dict(animated_armatures[0].chunk_path, l['name'] + str(i+1).zfill(2), 'nuccChunkLightDirc', reference=False, file=True))
            if l['type'] == 'AREA':
                chunk_maps.append(make_chunk_dict(animated_armatures[0].chunk_path, l['name'] + str(i+1).zfill(2), 'nuccChunkAmbient', reference=False, file=False))
                chunks.append(make_chunk_dict(animated_armatures[0].chunk_path, l['name'] + str(i+1).zfill(2), 'nuccChunkAmbient', reference=False, file=True))
    if animated_armatures:
        anm_path = anm_chunk_path if anm_chunk_path else animated_armatures[0].chunk_path
        anm_name = animated_armatures[0].action.name if animated_armatures[0].action else 'action'
        chunk_maps.append(make_chunk_dict(anm_path, anm_name, 'nuccChunkAnm', reference=False, file=False))
        chunks.append(make_chunk_dict(anm_path, anm_name, 'nuccChunkAnm', reference=False, file=True))
    for aa in animated_armatures:
        path = aa.chunk_path
        if 'extra_clump' not in aa.name:
            clump_chunk, clump_ref = make_chunk_dict(path, aa.name, 'nuccChunkClump', clump=aa)
            chunk_maps.append(clump_chunk)
            chunk_references.append(clump_ref)
            for bone in aa.bones:
                c, r = make_chunk_dict(path, bone, 'nuccChunkCoord')
                chunk_maps.append(c); chunk_references.append(r)
            for m in aa.materials:
                c, r = make_chunk_dict(path, m, 'nuccChunkMaterial')
                chunk_maps.append(c); chunk_references.append(r)
            for mo in aa.models:
                c, r = make_chunk_dict(path, mo, 'nuccChunkModel')
                chunk_maps.append(c); chunk_references.append(r)
        else:
            # simplified extra_clump handling
            for idx, bone in enumerate(aa.bones):
                coord_ref = make_chunk_dict_ref(path, bone, animated_armatures[0].bones[idx], 'nuccChunkCoord')
                chunk_references.append(coord_ref)
    page_json = {'Chunk Maps': chunk_maps, 'Chunk References': chunk_references, 'Chunks': chunks}
    export_path = os.path.join(directory, 'Exported Animations')
    page_path = os.path.join(export_path, f'[000] {animated_armatures[0].action.name} (nuccChunkAnm)') if animated_armatures and animated_armatures[0].action else os.path.join(export_path, '[000] action (nuccChunkAnm)')
    os.makedirs(page_path, exist_ok=True)
    with open(os.path.join(page_path, '_page.json'), 'w', encoding='utf-8') as f:
        json.dump(page_json, f, ensure_ascii=False, indent=4)

# Run
write_buffers()
write_json()
