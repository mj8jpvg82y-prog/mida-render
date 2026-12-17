# Photoreal studio shot of one catalog product (GLB) with Cycles: soft key light, warm sweep backdrop.
import bpy, json, os, sys, math, time, urllib.request
from mathutils import Vector
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, os.environ.get('OUTDIR', 'renders')); os.makedirs(OUT, exist_ok=True)
ITEMS = json.load(open(os.path.join(HERE, os.environ.get('ITEMS', 'items.json'))))
G = int(os.environ.get('GROUP', '0')); NG = int(os.environ.get('NGROUPS', '1'))
SAMPLES = int(os.environ.get('SAMPLES', '96')); RES = int(os.environ.get('RES', '1200'))
SOFT = ('sofa', 'corner', 'chair', 'dchair', 'bed', 'bar')

def setup_world():
    S = bpy.context.scene
    w = bpy.data.worlds.new('w'); S.world = w; w.use_nodes = True
    w.node_tree.nodes['Background'].inputs['Color'].default_value = (0.92, 0.88, 0.82, 1); w.node_tree.nodes['Background'].inputs['Strength'].default_value = 0.35
    S.render.engine = 'CYCLES'; S.cycles.device = 'CPU'; S.cycles.samples = SAMPLES; S.cycles.use_adaptive_sampling = True
    S.cycles.use_denoising = True; S.cycles.denoiser = 'OPENIMAGEDENOISE'; S.cycles.max_bounces = 6; S.cycles.sample_clamp_indirect = 6
    S.view_settings.view_transform = 'AgX'; S.view_settings.look = 'AgX - Medium High Contrast'; S.view_settings.exposure = float(os.environ.get('EXPOSURE', '-0.1'))
    S.render.resolution_x = S.render.resolution_y = RES; S.render.image_settings.file_format = 'JPEG'; S.render.image_settings.quality = 92
    # sweep backdrop: floor that curves up into a back wall
    bpy.ops.mesh.primitive_plane_add(size=1); bd = bpy.context.object; bd.name = 'backdrop'
    me = bd.data; import bmesh; bm = bmesh.new()
    W, R, N = 30.0, 3.0, 24; prof = [(-15.0, 0.0), (8.0 - R, 0.0)]
    for i in range(1, N + 1):
        a = math.pi / 2 * i / N; prof.append((8.0 - R + R * math.sin(a), R - R * math.cos(a)))
    prof.append((8.0, 15.0))
    rows = []
    for (y, z) in prof: rows.append([bm.verts.new((x, y, z)) for x in (-W / 2, W / 2)])
    for a, b in zip(rows, rows[1:]): bm.faces.new((a[0], a[1], b[1], b[0]))
    bm.to_mesh(me); bm.free()
    for p in me.polygons: p.use_smooth = True
    m = bpy.data.materials.new('bd'); m.use_nodes = True; b = m.node_tree.nodes['Principled BSDF']
    b.inputs['Base Color'].default_value = (0.86, 0.81, 0.74, 1); b.inputs['Roughness'].default_value = 0.95; me.materials.append(m)
    def area(name, loc, size, energy, col):
        l = bpy.data.lights.new(name, 'AREA'); l.size = size; l.energy = energy; l.color = col
        o = bpy.data.objects.new(name, l); S.collection.objects.link(o); o.location = loc
        o.rotation_euler = (-Vector(loc)).to_track_quat('-Z', 'Y').to_euler(); return o
    area('key', (-3.2, -3.0, 3.6), 3.0, 900, (1.0, 0.95, 0.88))
    area('fill', (3.6, -2.4, 1.6), 3.5, 260, (0.95, 0.97, 1.0))
    area('rim', (1.5, 4.0, 3.0), 2.0, 380, (1.0, 0.93, 0.85))
    cd = bpy.data.cameras.new('cam'); co = bpy.data.objects.new('cam', cd); S.collection.objects.link(co); S.camera = co
    return co

def clear_product():
    for o in list(bpy.data.objects):
        if o.get('prod'): bpy.data.objects.remove(o, do_unlink=True)

def load(it):
    fn = os.path.join(ROOT, os.environ.get('GLB_DIR', 'clean'), it['id'] + os.environ.get('GLB_SUFFIX', '') + '.glb')
    if not os.path.exists(fn):
        fn = '/tmp/' + it['id'] + '.glb'
        if not os.path.exists(fn): urllib.request.urlretrieve(it['glb'], fn)
    before = set(bpy.data.objects); bpy.ops.import_scene.gltf(filepath=fn); new = [o for o in bpy.data.objects if o not in before]
    for o in new: o['prod'] = 1
    meshes = [o for o in new if o.type == 'MESH']
    bpy.context.view_layer.update()
    if it.get('main_only'):  # keep only the main body: drop loose parts standing outside it (e.g. a coffee table baked in)
        bpy.ops.object.select_all(action='DESELECT')
        for o in meshes: o.select_set(True)
        bpy.context.view_layer.objects.active = meshes[0]
        bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT'); bpy.ops.mesh.separate(type='LOOSE'); bpy.ops.object.mode_set(mode='OBJECT')
        parts = [o for o in bpy.context.selected_objects if o.type == 'MESH']
        for o in parts: o['prod'] = 1
        bpy.context.view_layer.update()
        def bb(o):
            P = [o.matrix_world @ Vector(c) for c in o.bound_box]
            return Vector((min(p.x for p in P), min(p.y for p in P), min(p.z for p in P))), Vector((max(p.x for p in P), max(p.y for p in P), max(p.z for p in P)))
        big = max(parts, key=lambda o: len(o.data.vertices)); a0, a1 = bb(big); m = 0.03 * max(a1.x - a0.x, a1.y - a0.y)
        from mathutils.kdtree import KDTree
        vs = big.data.vertices; kd = KDTree(len(vs))
        for i, v in enumerate(vs): w = big.matrix_world @ v.co; kd.insert((w.x, w.y, 0), i)
        kd.balance(); m = 0.06 * max(a1.x - a0.x, a1.y - a0.y)
        drop = []
        for o in parts:
            if o is big: continue
            b0, b1 = bb(o); c = (b0 + b1) / 2
            if kd.find((c.x, c.y, 0))[2] > m and len(o.data.vertices) > 30: drop.append(o)
        for o in drop: bpy.data.objects.remove(o, do_unlink=True)
        print('MAIN_ONLY', it['id'], 'parts', len(parts), 'dropped', len(drop), flush=True)
        new = [o for o in bpy.data.objects if o.get('prod')]
        meshes = [o for o in new if o.type == 'MESH']
        bpy.context.view_layer.update()
    pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts))); mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    sz = mx - mn; tgt = Vector((it['w'] or sz.x * 100, it['d'] or sz.y * 100, it['h'] or sz.z * 100)) / 100
    root = bpy.data.objects.new('root', None); bpy.context.scene.collection.objects.link(root); root['prod'] = 1
    for o in new:
        if o.parent is None: o.parent = root
    for o in new:
        if o.parent is root: o.location -= Vector(((mn.x + mx.x) / 2, (mn.y + mx.y) / 2, mn.z))
    root.scale = (tgt.x / sz.x, tgt.y / sz.y, tgt.z / sz.z)
    soft = it['cat'] in SOFT
    for o in meshes:
        for p in o.data.polygons: p.use_smooth = True
        for s in o.material_slots:
            m = s.material
            if not m or not m.use_nodes or 'Principled BSDF' not in m.node_tree.nodes: continue
            b = m.node_tree.nodes['Principled BSDF']
            for k in ('Metallic', 'Roughness'):
                for l in list(b.inputs[k].links): m.node_tree.links.remove(l)
            b.inputs['Metallic'].default_value = 0.0; b.inputs['Roughness'].default_value = 0.88 if soft else 0.5
            if soft: b.inputs['Sheen Weight'].default_value = 0.3
    return tgt

def frame(co, tgt, ang_deg=32, el_deg=18):
    cd = co.data; cd.lens = 70
    r = max(tgt.x, tgt.y * 0.8, tgt.z * 1.25) * 1.9 + 0.6
    ang = math.radians(ang_deg); el = math.radians(el_deg)
    co.location = Vector((-r * math.sin(ang) * math.cos(el) * 0.9, -r * math.cos(ang) * math.cos(el), tgt.z * 0.5 + r * math.sin(el)))
    look = Vector((0, 0, tgt.z * 0.42)); co.rotation_euler = (look - co.location).to_track_quat('-Z', 'Y').to_euler()
    cd.sensor_fit = 'HORIZONTAL'
    # widen until the whole box fits with a margin
    import bpy_extras
    S = bpy.context.scene
    corners = [Vector((sx * tgt.x / 2, sy * tgt.y / 2, z)) for sx in (-1, 1) for sy in (-1, 1) for z in (0, tgt.z)]
    cd.lens = 220
    for _ in range(80):
        bpy.context.view_layer.update()
        pr = [bpy_extras.object_utils.world_to_camera_view(S, co, c) for c in corners]
        if all(0.07 < p.x < 0.93 and 0.14 < p.y < 0.86 for p in pr): break
        cd.lens *= 0.96

def audit(it, tgt):
    """flags a floor slab baked into the model: large upward-facing area at floor level"""
    area = 0.0
    for o in bpy.data.objects:
        if not o.get('prod') or o.type != 'MESH': continue
        mw = o.matrix_world
        for p in o.data.polygons:
            c = mw @ p.center
            if c.z < 0.012:
                n = (mw.to_3x3() @ p.normal).normalized()
                if abs(n.z) > 0.9: area += p.area * abs(mw.to_3x3().determinant())
    fp = tgt.x * tgt.y
    return {'id': it['id'], 'name': it['name'], 'cat': it['cat'], 'floor_ratio': round(area / fp, 3) if fp else 0}

bpy.ops.wm.read_factory_settings(use_empty=True)
co = setup_world()
for i, it in enumerate(ITEMS):
    if i % NG != G: continue
    if os.environ.get('ONLY_LOCAL') and not os.path.exists(os.path.join(ROOT, os.environ.get('GLB_DIR', 'clean'), it['id'] + os.environ.get('GLB_SUFFIX', '') + '.glb')): continue
    if os.environ.get('SKIP_EXISTING') and os.path.exists(os.path.join(OUT, it['id'] + '.jpg')): continue
    t = time.time()
    try:
        clear_product(); tgt = load(it)
        VIEWS = json.loads(os.environ.get('VIEWS') or '[["", 32, 18]]')  # [suffix, turn degrees, height degrees]
        for suf, a_deg, e_deg in VIEWS:
            fn_out = os.path.join(OUT, it['id'] + suf + '.jpg')
            if os.environ.get('SKIP_EXISTING') and os.path.exists(fn_out): continue
            frame(co, tgt, a_deg, e_deg)
            bpy.context.scene.render.filepath = fn_out; bpy.ops.render.render(write_still=True)
        print('RENDERED', it['cat'], it['id'], round(time.time() - t), 's', flush=True)
    except Exception as e:
        print('FAILED', it['id'], e, flush=True)
