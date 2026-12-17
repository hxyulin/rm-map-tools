# SPDX-License-Identifier: MIT OR Apache-2.0
"""Supplement reviewed RMUC 2027 runtime meshes with source inspection joints."""
import json
from pathlib import Path

import numpy as np

from gltf_scene import scene_nodes

POLICY = Path(__file__).resolve().parents[1] / 'rules/source-motion-rmuc2027.json'
# Reviewed frame and hardware shells containing the split deck, latch and casters.
# Index 1 occurs twice on the frame. Only the split platform has the unknown tag.
PLATFORM = {0: {1, 6}, 1: {27, 28, 40, 42, 45, 46, 47, 48, 49, 50, 279,
                           307, 336, 356, 376, 378, 379, 384, 385}}


def station(doc):
    """Keep one Dart product in local coordinates and both arena placements."""
    nodes = doc['nodes']
    groups, frames, roots = {}, {}, []
    parts = {'dart_station.door.slide': [], 'dart_station.platform.slide': []}
    selected = set()
    for i, world, parent in scene_nodes(doc):
        node = nodes[i]
        name = node.get('name', '')
        if name.startswith('dart-station/reviewed-'):
            group, side = map(int, name.split('reviewed-')[1].split('/runtime-'))
            frames[group, side] = world
            if side == 0:
                roots.append(i)
                groups[i] = group
        elif parent in groups:
            group = groups[i] = groups[parent]
            if 'mesh' not in node:
                continue
            if group == 2:
                parts['dart_station.door.slide'].append(i)
            else:
                meta = node.get('extras', {})
                if meta.get('motion_review_role') == 'unknown':
                    key = group, meta['native_shell_index']
                    selected.add(key)
                    parts['dart_station.platform.slide'].append(i)
    expected = {(g, s) for g, shells in PLATFORM.items() for s in shells}
    if selected != expected or len(parts['dart_station.platform.slide']) != len(expected):
        raise ValueError('unrecognized Dart platform partition')
    if len(roots) != 4 or set(frames) != {(g, s) for g in range(4) for s in range(2)}:
        raise ValueError('missing Dart product occurrence')
    if any(not np.allclose(w, frames[0, side], rtol=0, atol=1e-7)
           for (_, side), w in frames.items()):
        raise ValueError('Dart part placements differ')
    doc['scenes'][doc.get('scene', 0)]['nodes'] = roots
    for i in roots:
        nodes[i].pop('matrix')
    return parts, [frames[0, s] for s in range(2)]


def supplement(doc, name, source):
    policy = json.loads(POLICY.read_text())
    if policy['source_sha256'] != source:
        raise ValueError('source motion policy mismatch')
    nodes = doc['nodes']
    if name == 'base':
        units = next(s['units'] for s in policy['selections'] if s['group'] == 'base/dart-target/carriage')
        ids = {u.get('shell_id', u['body_id']) for u in units}
        members = [i for i, n in enumerate(nodes) if n.get('extras', {}).get('source_unit_id') in ids]
        if len(members) != len(ids) or {nodes[i]['extras']['source_unit_id'] for i in members} != ids:
            raise ValueError('incomplete Base target partition')
        parts = {'base.dart_target.slide': [i for i in members if 'mesh' in nodes[i]]}
        placements = None
    else:
        parts, placements = station(doc)
    rest = {i: (w, parent) for i, w, parent in scene_nodes(doc)}
    roots = doc['scenes'][doc.get('scene', 0)]['nodes']
    joints = []
    for identity, members in parts.items():
        rule = next(j for j in policy['joints'] if j['id'] == identity)
        if not members or any(nodes[i].get('children') for i in members):
            raise ValueError('expected moving mesh leaves')
        origin = len(nodes)
        pivot = np.array(rule['origin_product_local_mm'] or [0, 0, 0]) / 1000
        roots.append(origin)
        nodes.extend([{'name': identity + '.origin', 'translation': pivot.tolist(), 'children': [origin + 1]},
                      {'name': identity, 'children': members}])
        for i in members:
            world, parent = rest[i]
            nodes[parent]['children'].remove(i)
            local = world.copy()
            local[:3, 3] -= pivot
            for key in ('rotation', 'translation', 'scale'):
                nodes[i].pop(key, None)
            nodes[i]['matrix'] = local.ravel(order='F').tolist()
        limits = rule['limits']
        if limits:
            bounds = [limits['lower'], limits['upper']]
        else:
            preview = rule['inspection_preview']
            bounds = (preview['joint_coordinate_mm'] if 'joint_coordinate_mm' in preview else
                      [preview['minimum_extension_mm'], preview['maximum_extension_mm']])
        joints.append(dict(id=identity, type='prismatic', axis=rule['axis_product_local'],
                           origin_node=origin, motion_node=origin + 1, limits=[v / 1000 for v in bounds],
                           inspection_only=limits is None, source_rule=rule, mesh_nodes=members))
    for i, world, _ in scene_nodes(doc):
        if i in rest and not np.allclose(world, rest[i][0], atol=1e-9, rtol=0):
            raise ValueError('inspection rig changed rest geometry')
    return joints, placements
