# SPDX-License-Identifier: MIT OR Apache-2.0
# Copyright (c) 2026 hxyulin <hxyulin@proton.me>
"""Normalize the red Rune light swatches in a new RMUC 2027 field package."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from gltf_scene import read_glb, write_glb

SOURCE_SWATCH = [1.0, 0.0271, 0.0271]
OPTICAL_SWATCH = [1.0, 0.0, 0.0]


def checksum(path):
    return sha256(path.read_bytes()).hexdigest()


def normalize(document, arm_names):
    """Give each red arm's off-red strip the runtime optical swatch."""
    nodes = document['nodes']
    materials = document['materials']
    authored_mesh_count = len(document['meshes'])
    for arm in arm_names:
        matches = []
        for node in nodes:
            if not node.get('name', '').startswith(arm + '/') or 'mesh' not in node:
                continue
            mesh = document['meshes'][node['mesh']]
            for index, primitive in enumerate(mesh['primitives']):
                material = materials[primitive['material']]
                if material.get('extras', {}).get('step_colour_srgb') == SOURCE_SWATCH:
                    matches.append((node, index, material))
        if len(matches) != 1:
            raise ValueError(f'expected one off-red optical primitive on {arm}, found {len(matches)}')
        node, index, source = matches[0]
        material = deepcopy(source)
        material['name'] = 'red Rune optical strip'
        color = material['pbrMetallicRoughness']['baseColorFactor']
        color[:3] = OPTICAL_SWATCH
        # Preserve the original STEP swatch in extras for provenance.
        mesh = deepcopy(document['meshes'][node['mesh']])
        mesh['primitives'][index]['material'] = len(materials)
        materials.append(material)
        document['meshes'].append(mesh)
        node['mesh'] = authored_mesh_count
        authored_mesh_count += 1


def package(source, output):
    if output.exists() or output == source or source in output.parents:
        raise ValueError('output must be new and outside source')
    manifest = json.loads((source / 'manifest.json').read_text())
    rune = manifest['assets']['rune']
    visual = Path(rune['visual'])
    if not (source / visual).resolve().is_relative_to(source):
        raise ValueError('Rune visual must be inside the source package')
    if checksum(source / visual) != rune['visual_sha256']:
        raise ValueError('Rune visual checksum does not match the source manifest')
    red, _blue = json.loads((source / 'rmuc2027-bindings.json').read_text())['rune_arms']
    if len(red) != 5 or len(set(red)) != 5:
        raise ValueError('expected five distinct red Rune arm bindings')
    document, binary = read_glb(source / visual)
    normalize(document, red)

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staged = Path(temporary) / 'field'
        shutil.copytree(source, staged)
        write_glb(staged / visual, document, binary)
        rune['visual_sha256'] = checksum(staged / visual)
        (staged / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
        staged.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    package(args.source.resolve(), args.out.resolve())
