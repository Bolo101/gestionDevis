import unittest

from db import DEFAULT_SETTINGS
from fiscal import compute_financials


class TestMicro(unittest.TestCase):
    def calcul(self, **reglages):
        s = dict(DEFAULT_SETTINGS, regime_micro=1.0, **reglages)
        return compute_financials(10000, 20000, 6000, 1000, s)

    def test_cotisations_et_abattement(self):
        f = self.calcul()
        # 10000 x 12,82 % + 20000 x 21,98 %
        self.assertAlmostEqual(f["cotisations"], 5678.0)
        self.assertAlmostEqual(f["revenu_imposable"], 2900 + 10000)
        self.assertAlmostEqual(f["net_apres_ir"], 30000 - 7000 - 5678 - f["ir"]["impot"])

    def test_versement_liberatoire(self):
        self.assertAlmostEqual(self.calcul(micro_vfl=1.0)["ir"]["impot"], 100 + 340)
