# Clean catalog GLBs: 'plate' = cut the floor slab baked under the item; 'extra' = keep only the main body.
# Writes clean/<id>.glb and appends to clean/report.json lines.
import bpy, json, os, sys, urllib.request, bmesh
from mathutils import Vector
from mathutils.kdtree import KDTree
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); OUT = os.path.join(ROOT, 'clean'); os.makedirs(OUT, exist_ok=True)
G = int(os.environ.get('GROUP', '0')); NG = int(os.environ.get('NGROUPS', '1'))
ITEMS = json.load(open(os.path.join(ROOT, 'render', os.environ.get('ITEMS', 'fix_items.json'))))

def world_pts(o): return [o.matrix_world @ v.co for v in o.data.vertices]

def cut_plate(meshes, PT=0.03):
    P = [p for o in meshes for p in world_pts(o)]; z0 = min(p.z for p in P); H = max(p.z for p in P) - z0
    t = float(PT) * H; n = 0
    for o in meshes:
        bm = bmesh.new(); bm.from_mesh(o.data); mw = o.matrix_world
        kill = [f for f in bm.faces if all((mw @ v.co).z < z0 + t for v in f.verts)]
        n += len(kill); bmesh.ops.delete(bm, geom=kill, context='FACES')
        loose = [v for v in bm.verts if not v.link_faces]; bmesh.ops.delete(bm, geom=loose, context='VERTS')
        bm.to_mesh(o.data); bm.free()
    return n

def cut_plate2(meshes, band=0.12):
    """floor slab that is not at the very bottom: drop flat (up/down facing) faces in the lowest band, then the small islands left there"""
    P = [p for o in meshes for p in world_pts(o)]; z0 = min(p.z for p in P); H = max(p.z for p in P) - z0; n = 0
    for o in meshes:
        bm = bmesh.new(); bm.from_mesh(o.data); mw = o.matrix_world; R = mw.to_3x3()
        kill = [f for f in bm.faces if (mw @ f.calc_center_median()).z < z0 + band * H and abs((R @ f.normal).normalized().z) > 0.7]
        n += len(kill); bmesh.ops.delete(bm, geom=kill, context='FACES')
        seen = set()
        for f in list(bm.faces):
            if f in seen or not f.is_valid: continue
            isl, st = [], [f]
            while st:
                g = st.pop()
                if g in seen: continue
                seen.add(g); isl.append(g)
                for e in g.edges:
                    for h in e.link_faces:
                        if h not in seen: st.append(h)
            if len(isl) < 400 and all((mw @ v.co).z < z0 + band * H for g in isl for v in g.verts):
                bmesh.ops.delete(bm, geom=isl, context='FACES'); n += len(isl)
        bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context='VERTS'); bm.to_mesh(o.data); bm.free()
    return n

def box_cut(meshes, it):
    """delete faces by their position in the top view: u = across (0 left .. 1 right), v = down the image (0 top .. 1 bottom)"""
    mn, mx = Vector(it['top']['min']), Vector(it['top']['max']); n = 0
    for o in meshes:
        bm = bmesh.new(); bm.from_mesh(o.data); mw = o.matrix_world; kill = []
        for f in bm.faces:
            c = mw @ f.calc_center_median(); u = (c.x - mn.x) / (mx.x - mn.x); v = 1 - (c.y - mn.y) / (mx.y - mn.y)
            inside = lambda b: b[0] <= u <= b[1] and b[2] <= v <= b[3]
            if any(inside(b) for b in it.get('cut', [])) or ('keep' in it and not inside(it['keep'])): kill.append(f)
        n += len(kill); bmesh.ops.delete(bm, geom=kill, context='FACES')
        bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context='VERTS'); bm.to_mesh(o.data); bm.free()
    return n

def main_only(meshes):
    bpy.ops.object.select_all(action='DESELECT')
    for o in meshes: o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT'); bpy.ops.mesh.separate(type='LOOSE'); bpy.ops.object.mode_set(mode='OBJECT')
    parts = [o for o in bpy.data.objects if o.type == 'MESH']; bpy.context.view_layer.update()
    big = max(parts, key=lambda o: len(o.data.vertices)); W = world_pts(big)
    kd = KDTree(len(W))
    for i, w in enumerate(W): kd.insert((w.x, w.y, 0), i)
    kd.balance(); span = max(max(p.x for p in W) - min(p.x for p in W), max(p.y for p in W) - min(p.y for p in W)); m = 0.06 * span
    drop = []
    for o in parts:
        if o is big: continue
        P = world_pts(o); c = sum(P, Vector()) / len(P)
        if kd.find((c.x, c.y, 0))[2] > m and len(P) > 30: drop.append(o)
    for o in drop: bpy.data.objects.remove(o, do_unlink=True)
    keep = [o for o in bpy.data.objects if o.type == 'MESH']
    bpy.ops.object.select_all(action='DESELECT')
    for o in keep: o.select_set(True)
    bpy.context.view_layer.objects.active = big; bpy.ops.object.join()
    return len(drop)

for i, it in enumerate(ITEMS):
    if i % NG != G: continue
    bpy.ops.wm.read_factory_settings(use_empty=True)
    fn = '/tmp/' + it['id'] + '.glb'; urllib.request.urlretrieve(it['glb'], fn)
    bpy.ops.import_scene.gltf(filepath=fn)
    meshes = [o for o in bpy.data.objects if o.type == 'MESH']
    r = cut_plate(meshes, it.get('plate_t', 0.03)) if it['fix'] == 'plate' else cut_plate2(meshes) if it['fix'] == 'plate2' else box_cut(meshes, it) if it['fix'] == 'box' else main_only(meshes)
    for o in [o for o in bpy.data.objects if o.type == 'MESH']:  # shared smooth normals: no vertex split per face on export
        o.data.polygons.foreach_set('use_smooth', [True] * len(o.data.polygons))
    out = os.path.join(OUT, it['id'] + '.glb')
    bpy.ops.export_scene.gltf(filepath=out, export_format='GLB', export_yup=True, export_apply=True, export_tangents=False, export_jpeg_quality=85)
    print('CLEAN', it['fix'], it['id'], r, os.path.getsize(out), flush=True)
