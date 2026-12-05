"""
Renders the evenining213 local logo + intro animation with Blender (Cycles).

    blender --background --python blender/make_logo.py -- <output_dir> [frames] [size] [samples]

A frosted ice crystal floats inside a pastel glow ring on a snowy white background.
Frames 1-24 scale the emblem in, the rest is a slow loopable spin.
"""
import math
import random
import sys

import bpy

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = argv[0] if argv else "//out"
FRAMES = int(argv[1]) if len(argv) > 1 else 96
SIZE = int(argv[2]) if len(argv) > 2 else 720
SAMPLES = int(argv[3]) if len(argv) > 3 else 48

# ---------- clean scene ----------
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.frame_start, scene.frame_end = 1, FRAMES
scene.render.fps = 30


def hex_rgba(h, a=1.0):
    h = h.lstrip("#")
    srgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb]
    return (*lin, a)


# ---------- world: snowy white ----------
world = bpy.data.worlds.new("Snow")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes["Background"]
bg.inputs["Color"].default_value = hex_rgba("#f6f8fc")
bg.inputs["Strength"].default_value = 1.0

# ---------- materials ----------
def glass_material():
    m = bpy.data.materials.new("Ice")
    m.use_nodes = True
    p = m.node_tree.nodes["Principled BSDF"]
    p.inputs["Base Color"].default_value = hex_rgba("#eaf3ff")
    p.inputs["Roughness"].default_value = 0.08
    p.inputs["IOR"].default_value = 1.45
    for name in ("Transmission Weight", "Transmission"):
        if name in p.inputs:
            p.inputs[name].default_value = 1.0
            break
    return m


def frost_material():
    m = bpy.data.materials.new("Frost")
    m.use_nodes = True
    p = m.node_tree.nodes["Principled BSDF"]
    p.inputs["Base Color"].default_value = hex_rgba("#ffffff")
    p.inputs["Roughness"].default_value = 0.35
    for name in ("Transmission Weight", "Transmission"):
        if name in p.inputs:
            p.inputs[name].default_value = 0.9
            break
    return m


def rainbow_material():
    """Emission whose color runs around the ring: blue -> pink -> yellow -> mint -> blue."""
    m = bpy.data.materials.new("Glow")
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.inputs["Strength"].default_value = 1.5
    coord = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    atan = nt.nodes.new("ShaderNodeMath")
    atan.operation = "ARCTAN2"
    mapr = nt.nodes.new("ShaderNodeMapRange")
    mapr.inputs["From Min"].default_value = -math.pi
    mapr.inputs["From Max"].default_value = math.pi
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    cr = ramp.color_ramp
    stops = [(0.0, "#7fb0ff"), (0.25, "#ffa8d6"), (0.5, "#ffe08a"), (0.75, "#93f0cf"), (1.0, "#7fb0ff")]
    cr.elements[0].position, cr.elements[0].color = stops[0][0], hex_rgba(stops[0][1])
    cr.elements[1].position, cr.elements[1].color = stops[-1][0], hex_rgba(stops[-1][1])
    for pos, col in stops[1:-1]:
        e = cr.elements.new(pos)
        e.color = hex_rgba(col)
    nt.links.new(coord.outputs["Object"], sep.inputs[0])
    nt.links.new(sep.outputs["Y"], atan.inputs[0])
    nt.links.new(sep.outputs["X"], atan.inputs[1])
    nt.links.new(atan.outputs[0], mapr.inputs["Value"])
    nt.links.new(mapr.outputs["Result"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], emit.inputs["Color"])
    nt.links.new(emit.outputs[0], out.inputs["Surface"])
    return m


# ---------- emblem ----------
root = bpy.data.objects.new("Emblem", None)
scene.collection.objects.link(root)

bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=1.0)
crystal = bpy.context.active_object
crystal.name = "Crystal"
crystal.scale = (0.85, 0.85, 1.25)
crystal.data.materials.append(glass_material())
bev = crystal.modifiers.new("Bevel", "BEVEL")
bev.width, bev.segments = 0.03, 3
crystal.parent = root

bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=0.42)
core = bpy.context.active_object
core.name = "Core"
core.scale = (0.9, 0.9, 1.2)
core.data.materials.append(frost_material())
core.parent = crystal

bpy.ops.mesh.primitive_torus_add(major_radius=1.75, minor_radius=0.085, major_segments=160, minor_segments=24)
ring = bpy.context.active_object
ring.name = "Ring"
ring.rotation_mode = "ZXY"  # spin in its own plane, then tilt toward the camera
ring.rotation_euler = (math.radians(72), 0, 0)
ring.data.materials.append(rainbow_material())
bpy.ops.object.shade_smooth()
ring.parent = root


# snow flakes drifting around the emblem
random.seed(213)
flake_mat = bpy.data.materials.new("Flake")
flake_mat.use_nodes = True
flake_mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = hex_rgba("#ffffff")
flakes = []
for i in range(26):
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=random.uniform(0.025, 0.06))
    f = bpy.context.active_object
    f.location = (random.uniform(-2.6, 2.6), random.uniform(-1.5, 1.5), random.uniform(-2.4, 2.4))
    f.data.materials.append(flake_mat)
    flakes.append(f)

# ---------- lights (pastel, so the ice picks up color) ----------
def area(name, loc, color, energy, size=3.0):
    d = bpy.data.lights.new(name, "AREA")
    d.energy, d.size, d.color = energy, size, color[:3]
    o = bpy.data.objects.new(name, d)
    o.location = loc
    scene.collection.objects.link(o)
    c = o.constraints.new("TRACK_TO")
    c.target = root
    return o


area("Key", (3.5, -4.5, 4.0), (1.0, 0.98, 0.96), 900)
area("Blue", (-4.5, -2.0, 1.5), hex_rgba("#9cc2ff"), 500)
area("Pink", (4.5, 1.5, -2.5), hex_rgba("#ffb3dc"), 450)
area("Rim", (0.0, 4.5, 3.0), (1, 1, 1), 600)

# ---------- camera ----------
cam_data = bpy.data.cameras.new("Cam")
cam_data.lens = 55
cam = bpy.data.objects.new("Cam", cam_data)
cam.location = (0, -8.2, 0.35)
scene.collection.objects.link(cam)
tc = cam.constraints.new("TRACK_TO")
tc.target = root
scene.camera = cam

# ---------- animation ----------
def key(obj, frame, **props):
    for k, v in props.items():
        setattr(obj, k, v)
        obj.keyframe_insert(k, frame=frame)


intro = min(24, FRAMES // 4)
key(root, 1, scale=(0.001, 0.001, 0.001))
key(root, intro, scale=(1.06, 1.06, 1.06))
key(root, intro + 8, scale=(1.0, 1.0, 1.0))
key(crystal, 1, rotation_euler=(0, 0, 0))
key(crystal, FRAMES, rotation_euler=(0, 0, math.radians(360)))
key(ring, 1, rotation_euler=(math.radians(72), 0, 0))
key(ring, FRAMES, rotation_euler=(math.radians(72), 0, math.radians(-120)))
for f in flakes:
    z0 = f.location.z
    key(f, 1, location=(f.location.x, f.location.y, z0 + 0.5))
    key(f, FRAMES, location=(f.location.x, f.location.y, z0 - 0.5))

for obj in [root, crystal, ring] + flakes:
    if obj.animation_data and obj.animation_data.action:
        try:
            for fc in obj.animation_data.action.fcurves:
                for kp in fc.keyframe_points:
                    kp.interpolation = "LINEAR" if obj is not root else "BEZIER"
        except AttributeError:
            pass  # Blender 5 layered actions: keep default easing

# ---------- render settings ----------
r = scene.render
r.engine = "CYCLES"
r.resolution_x = r.resolution_y = SIZE
r.film_transparent = False
r.image_settings.file_format = "PNG"
r.filepath = OUT.rstrip("/\\") + "/frame_"
scene.view_settings.view_transform = "Standard"
scene.cycles.samples = SAMPLES
scene.cycles.use_denoising = True
try:
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for dev_type in ("OPTIX", "CUDA"):
        try:
            prefs.compute_device_type = dev_type
            prefs.get_devices()
            if any(d.type == dev_type for d in prefs.devices):
                break
        except TypeError:
            continue
    for d in prefs.devices:
        d.use = d.type != "CPU"
    scene.cycles.device = "GPU"
    print("Cycles device:", prefs.compute_device_type)
except Exception as e:  # fall back to CPU
    print("GPU setup failed, rendering on CPU:", e)

bpy.ops.render.render(animation=True)
print("DONE", OUT)
