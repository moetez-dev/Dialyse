"""Regression guard: demo simulators must follow the project PA convention.

The project documents arterial pressure (PA) as a positive value in mmHg
(normal 90-180, critical 70-200). A simulator that emits negative PA values
would make every demo reading look like a sign-convention incident. These
tests lock the three simulator entry points to the documented convention.
"""

import importlib.util
import re
from pathlib import Path

from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[4]
EDGE_CLIENT = REPO_ROOT / "app" / "api" / "mqtt" / "edge_client.py"
ROOT_SIMULATORS = (REPO_ROOT / "simulator.py", REPO_ROOT / "mqtt_simulator.py")
PA_LITERAL = re.compile(r'"PA"\s*:\s*(-?\d+(?:\.\d+)?)')


def load_edge_client():
    spec = importlib.util.spec_from_file_location("edge_client_under_test", EDGE_CLIENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SimulatorPAConventionTests(SimpleTestCase):
    def test_edge_client_generates_positive_pa(self):
        module = load_edge_client()
        for _ in range(100):
            reading = module.generate_simulated_reading("M001")
            self.assertGreater(reading["PA"], 0)
            self.assertLessEqual(reading["PA"], 300)

    def test_root_simulators_declare_positive_pa(self):
        for path in ROOT_SIMULATORS:
            with self.subTest(path=path.name):
                match = PA_LITERAL.search(path.read_text(encoding="utf-8"))
                self.assertIsNotNone(match, f"PA introuvable dans {path.name}")
                self.assertGreater(
                    float(match.group(1)),
                    0,
                    f"{path.name} doit utiliser une PA positive (mmHg)",
                )
