# SPDX-License-Identifier: MIT OR Apache-2.0
"""Integration checks against the optional, reviewed 2027 package."""
from pathlib import Path
import unittest

import numpy as np

from articulated_scene import link_poses, load_asset, semantic_assets, topology

FIELD = Path(__file__).resolve().parents[2] / 'rm-simulator/field-2027'


@unittest.skipUnless((FIELD / 'rmuc2027-bindings.json').exists(), 'requires the 2027 simulator assets')
class InspectionTests(unittest.TestCase):
    def test_reviewed_sliders(self):
        expected = {'base.dart_target.slide': (9, [-.28, .28]),
                    'dart_station.door.slide': (11, [-1.157991188781261, 0]),
                    'dart_station.platform.slide': (21, [0, 1])}
        found = set()
        for args in semantic_assets(FIELD, inspection=True):
            if args[1] not in ('base', 'dart-station'):
                continue
            asset = load_asset(*args)
            graph = asset['graph']
            self.assertEqual(len(asset['placements']), 2)
            for key in graph.keys() & expected.keys():
                found.add(key)
                count, bounds = expected[key]
                joint = graph[key]['joint']
                np.testing.assert_allclose(joint['limits'], bounds)
                for kind in ('visual', 'collision'):
                    doc = asset['documents'][kind][0]
                    binding = asset['semantics']['files'][kind]
                    _, owners = topology(doc, binding)
                    self.assertEqual(sum(owner == key and 'mesh' in doc['nodes'][i]
                                         for i, owner in owners.items()), count)
                rest = link_poses(graph)
                for q in joint['limits']:
                    posed = link_poses(graph, {key: q})
                    for link in graph:
                        delta = posed[link][:3, 3] - rest[link][:3, 3]
                        target = np.asarray(joint['axis']) * q if link == key else np.zeros(3)
                        np.testing.assert_allclose(delta, target, atol=1e-10)
        self.assertEqual(found, expected.keys())
