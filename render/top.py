# Orthographic top view of a model, framed exactly on its bounding box (image x = model x, image y = model y), for marking regions.
import bpy, json, os, urllib.request
from mathutils import Vector
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); OUT = os.path.join(ROOT, 'top'); os.makedirs(OUT, exist_ok=True)
for it in json.load(open(os.path.join(ROOT, 'render', 'extra_items.json'))):
    bpy.ops.wm.read_factory_settings(use_empty=True); S = bpy.context.scene
    fn = '/tmp/' + it['id'] + '.glb'; urllib.request.urlretrieve(it['glb'], fn); bpy.ops.import_scene.gltf(filepath=fn)
    ms = [o for o in bpy.data.objects if o.type == 'MESH']; bpy.context.view_layer.update()
    P = [o.matrix_world @ v.co for o in ms for v in o.data.vertices]
    mn = Vector((min(p.x for p in P), min(p.y for p in P), min(p.z for p in P))); mx = Vector((max(p.x for p in P), max(p.y for p in P), max(p.z for p in P)))
    sx, sy = mx.x - mn.x, mx.y - mn.y; s = max(sx, sy)
    cd = bpy.data.cameras.new('c'); cd.type = 'ORTHO'; cd.ortho_scale = s; co = bpy.data.objects.new('c', cd); S.collection.objects.link(co); S.camera = co
    co.location = ((mn.x + mx.x) / 2, (mn.y + mx.y) / 2, mx.z + 5); co.rotation_euler = (0, 0, 0)
    S.render.resolution_x = round(1000 * sx / s); S.render.resolution_y = round(1000 * sy / s)
    w = bpy.data.worlds.new('w'); S.world = w; w.use_nodes = True; w.node_tree.nodes['Background'].inputs['Strength'].default_value = 1.2
    S.render.engine = 'CYCLES'; S.cycles.samples = 16; S.cycles.use_denoising = True; S.render.image_settings.file_format = 'JPEG'
    S.render.filepath = os.path.join(OUT, it['id'] + '.jpg'); bpy.ops.render.render(write_still=True)
    json.dump({'min': list(mn), 'max': list(mx)}, open(os.path.join(OUT, it['id'] + '.json'), 'w'))
    print('TOP', it['id'], flush=True)
