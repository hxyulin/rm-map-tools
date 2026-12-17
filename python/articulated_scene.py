# SPDX-License-Identifier: MIT OR Apache-2.0
"""Rigid links derived from semantic GLB motion boundaries, without CAD imports."""
import copy
import hashlib
import json
from pathlib import Path

import numpy as np
from gltf_scene import local_matrix, mesh_instances, read_glb, scene_nodes


def checked_file(root, name, digest=None):
    root = Path(root).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError('asset path escapes package')
    if digest and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f'hash mismatch: {path}')
    return path


def rigid(matrix):
    matrix = np.asarray(matrix, float)
    if (matrix.shape != (4, 4) or not np.isfinite(matrix).all()
            or not np.allclose(matrix[3], [0, 0, 0, 1])
            or not np.allclose(matrix[:3, :3].T @ matrix[:3, :3], np.eye(3), atol=1e-6)
            or not np.isclose(np.linalg.det(matrix[:3, :3]), 1, atol=1e-6)):
        raise ValueError('joint frames and placements must be rigid transforms')
    return matrix


def placement(record):
    if 'matrix_local_to_arena' in record:
        return rigid(record['matrix_local_to_arena'])
    return rigid(local_matrix({'translation': record.get('translation_m', [0, 0, 0]),
                               'rotation': record.get('rotation_xyzw', [0, 0, 0, 1])}))


def topology(document, binding):
    traversal = list(scene_nodes(document))
    worlds = {i: w for i, w, _ in traversal}
    joints = copy.deepcopy(binding.get('joints', []))
    ids = [j['id'] for j in joints]
    motions = [j['motion_node'] for j in joints]
    if 'root' in ids or len(set(ids)) != len(ids) or len(set(motions)) != len(motions):
        raise ValueError('duplicate joint ID or motion node')
    by_node = {j['motion_node']: j for j in joints}
    owners, links = {}, {'root': {'id': 'root', 'parent': None, 'rest': np.eye(4).tolist()}}
    for index, world, parent in traversal:
        owner = owners.get(parent, 'root')
        if index in by_node:
            j = by_node[index]
            if j['type'] not in ('continuous', 'revolute', 'prismatic'):
                raise ValueError('unsupported joint type')
            axis = np.asarray(j['axis'], float)
            if axis.shape != (3,) or not np.isfinite(axis).all() or not np.isclose(np.linalg.norm(axis), 1):
                raise ValueError('invalid joint axis')
            if parent != j['origin_node'] or not np.allclose(local_matrix(document['nodes'][index]), np.eye(4)):
                raise ValueError('joint motion node must be identity beneath its origin')
            if 'limits' in j:
                lo, hi = j['limits']
                if not np.isfinite([lo, hi]).all() or not lo <= 0 <= hi or j['type'] == 'continuous':
                    raise ValueError('invalid physical limits')
            rest = rigid(world)
            parent_rest = np.asarray(links[owner]['rest'])
            links[j['id']] = {'id': j['id'], 'parent': owner, 'rest': rest.tolist(),
                              'parent_to_joint': (np.linalg.inv(parent_rest) @ rest).tolist(), 'joint': j}
            owner = j['id']
        owners[index] = owner
    if set(motions) - worlds.keys():
        raise ValueError('joint outside selected scene')
    return links, owners


def link_poses(graph, coordinates=None):
    """Asset-local forward kinematics. Coordinates use metres and radians."""
    from scipy.spatial.transform import Rotation
    coordinates = coordinates or {}
    if set(coordinates) - (graph.keys() - {'root'}):
        raise ValueError('unknown joint coordinate')
    poses = {'root': np.eye(4)}
    for name, link in graph.items():
        if name == 'root':
            continue
        j = link['joint']
        q = float(coordinates.get(name, 0))
        if not np.isfinite(q) or ('limits' in j and not j['limits'][0] <= q <= j['limits'][1]):
            raise ValueError('invalid joint coordinate or outside physical limits')
        if q and j.get('geometry_binding') == 'frames_only':
            raise ValueError('frames-only joint has no verified moving geometry')
        delta = np.eye(4)
        if j['type'] == 'prismatic':
            delta[:3, 3] = np.asarray(j['axis']) * q
        else:
            delta[:3, :3] = Rotation.from_rotvec(np.asarray(j['axis']) * q).as_matrix()
        poses[name] = poses[link['parent']] @ np.asarray(link['parent_to_joint']) @ delta
    return poses


def extract_geometry(document, binary, binding, graph, geometry_to_asset=None):
    own_graph, owners = topology(document, binding)
    if own_graph.keys() != graph.keys():
        raise ValueError('visual/collision joint IDs differ')
    for name in graph:
        a, b = own_graph[name], graph[name]
        if a['parent'] != b['parent'] or not np.allclose(a['rest'], b['rest'], atol=1e-6):
            raise ValueError('visual/collision joint frames differ')
        if name != 'root' and any(a['joint'].get(k) != b['joint'].get(k)
                                   for k in ('axis', 'type', 'limits', 'geometry_binding')):
            raise ValueError('visual/collision joint definitions differ')
    geometry = []
    for ni, pi, points, triangles, material in mesh_instances(document, binary):
        owner = owners[ni]
        inverse = np.linalg.inv(np.asarray(graph[owner]['rest']))
        if geometry_to_asset is not None:
            inverse = inverse @ geometry_to_asset
        points = points @ inverse[:3, :3].T + inverse[:3, 3]
        mat = document.get('materials', [])[material] if material is not None else {}
        color = mat.get('pbrMetallicRoughness', {}).get('baseColorFactor', [0.7, 0.7, 0.7, 1])
        geometry.append({'link': owner, 'node': ni, 'primitive': pi, 'points': points,
                         'triangles': triangles, 'color': color,
                         'metadata': document['nodes'][ni].get('extras', {})})
    return geometry


def runtime_joints(document, motions):
    """Resolve the simulator's named joints separately for each GLB."""
    joints = []
    for index, world, parent in scene_nodes(document):
        node = document['nodes'][index]
        meta = node.get('extras', {}).get('rm', {})
        if 'axis' not in meta:
            continue
        motion = next((m for m in motions if m['id'] == meta['id']), None)
        if (not motion or node['name'] != motion['id'] or meta['axis'] != motion['axis']
                or meta['limits_m'] != motion['limits']
                or not np.allclose(world[:3, 3], motion['pivot_m'], atol=1e-7, rtol=0)
                or not np.allclose(world[:3, :3], np.eye(3))):
            raise ValueError('runtime joint disagrees with binding')
        joint = {'id': motion['id'], 'origin_node': parent, 'motion_node': index,
                 'axis': motion['axis'], 'type': 'continuous'}
        if motion['limits'] is not None:
            joint.update(type='prismatic', limits=motion['limits'])
        joints.append(joint)
    if not motions or sorted(j['id'] for j in joints) != sorted(m['id'] for m in motions):
        raise ValueError('missing or duplicate runtime joint')
    return joints


def outpost_frame(document, placements):
    # Reviewed packages can carry the second occurrence in the first one's
    # frame. Only undo that exact placement transform, never a fitted offset.
    frames = [w for i, w, _ in scene_nodes(document)
              if document['nodes'][i].get('name') == 'outpost/reviewed-0/runtime-0']
    if not frames or (len(frames) == 1 and np.allclose(frames[0], np.eye(4))):
        return np.eye(4)
    if (len(frames) != 1 or len(placements) != 2 or not np.allclose(
            placements[0] @ frames[0], placements[1], atol=2e-6, rtol=0)):
        raise ValueError('unexpected reviewed outpost frame')
    return np.linalg.inv(rigid(frames[0]))


def load_asset(root, name, entry):
    placements = [placement(p) for p in entry.get('placements_in_source_arena_frame', [])]
    if 'runtime_motions' in entry:
        docs = {kind: read_glb(checked_file(root, entry[kind], entry[kind + '_sha256']))
                for kind in ('visual', 'collision')}
        binding = {'id': name, 'files': {}}
        for kind, (doc, _) in docs.items():
            motions = entry['runtime_motions']
            joints = runtime_joints(doc, motions) if motions else []
            if 'inspection_source' in entry:
                from inspection_motion import supplement
                extra, poses = supplement(doc, name, entry['inspection_source'])
                joints.extend(extra)
                if poses is not None:
                    if placements and not np.allclose(placements, poses):
                        raise ValueError('inconsistent inspection placements')
                    placements = [rigid(p) for p in poses]
            binding['files'][kind] = {'file': entry[kind], 'sha256': entry[kind + '_sha256'],
                                      'joints': joints}
        context = {'rmuc2027_bindings': entry['runtime_source']}
        if name == 'outpost':
            frame = outpost_frame(docs['visual'][0], placements)
            if not np.allclose(frame, outpost_frame(docs['collision'][0], placements)):
                raise ValueError('outpost visual and collision frames differ')
            context['geometry_to_asset'] = frame.tolist()
    else:
        ref = entry['semantics']
        sidepath = checked_file(root, ref['file'])
        sidecar = json.loads(sidepath.read_text())
        if sidecar.get('schema_version') != 1:
            raise ValueError('unsupported semantic schema')
        binding = sidecar['assets'][ref['asset']]
        docs = {}
        for kind in ('visual', 'collision'):
            record = binding['files'][kind]
            path = checked_file(root, record['file'], record['sha256'])
            if path != checked_file(root, entry[kind], entry.get(kind + '_sha256')):
                raise ValueError('manifest and semantic file differ')
            docs[kind] = read_glb(path)
        context = {k: v for k, v in sidecar.items() if k != 'assets'}
    geometry = {}
    graph, _ = topology(docs['visual'][0], binding['files']['visual'])
    for kind in docs:
        geometry[kind] = extract_geometry(*docs[kind], binding['files'][kind], graph,
                                         context.get('geometry_to_asset'))
        for motion in entry.get('runtime_motions', []):
            nodes = docs[kind][0]['nodes']
            bodies = {nodes[g['node']]['name'] for g in geometry[kind] if g['link'] == motion['id']}
            if not bodies or bodies != set(motion['bodies']):
                raise ValueError(f'{name}/{kind}: moving meshes disagree with runtime binding')
    return {'name': name, 'graph': graph, 'geometry': geometry, 'documents': docs,
            'semantics': binding,
            'semantic_context': context,
            'placements': [p.tolist() for p in placements],
            'source_entry': entry, 'source_directory': str(Path(root).resolve())}


def semantic_assets(root, inspection=False):
    """Load semantic assets, including the reference equipment subpackage."""
    root = Path(root)
    manifest = json.loads((root / 'manifest.json').read_text())
    if 'rmuc2027_bindings' in manifest:
        ref = manifest['rmuc2027_bindings']
        runtime = json.loads(checked_file(root, ref['file'], ref['sha256']).read_text())
        equipment = json.loads(checked_file(root, 'equipment/manifest.json').read_text())
        if (runtime['schema_version'] != 2 or runtime['source_sha256'] != manifest['source_sha256']
                or equipment['source_sha256'] != manifest['source_sha256']):
            raise ValueError('incompatible RMUC 2027 bindings')
        if inspection:
            yield root, 'dart-station', dict(manifest['assets']['arena-static'], runtime_motions=[],
                                             runtime_source=ref, inspection_source=runtime['source_sha256'])
        for name in ('outpost', 'base', 'rune'):
            motions = runtime.get(name + '_motion')
            if motions:
                package, directory = (equipment, root / 'equipment') if name == 'base' else (manifest, root)
                entry = dict(package['assets'][name], runtime_motions=motions, runtime_source=ref)
                if inspection and name == 'base':
                    entry['inspection_source'] = runtime['source_sha256']
                yield directory, name, entry
        return
    articulation = manifest.get('articulation', {})
    if articulation.get('file'):
        checked_file(root, articulation['file'], articulation.get('sha256'))
    for name, entry in manifest['assets'].items():
        if entry.get('semantics'):
            yield root, name, entry
    ref = manifest.get('reference_equipment')
    if ref:
        path = checked_file(root, ref['file'], ref.get('sha256'))
        yield from semantic_assets(path.parent)
