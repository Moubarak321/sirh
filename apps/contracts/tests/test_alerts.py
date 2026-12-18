import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase

from apps.accounts.tests.factories import make_client, make_contract, make_employee, make_entity, make_user, seed
from apps.contracts import alerts, services
from apps.core import params
from apps.core import services as core_services
from apps.core.params import DEFAULTS

TODAY = datetime.date.today()


def in_days(n):
    return TODAY + datetime.timedelta(days=n)


class AlertTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a, cls.b = make_entity("a", "A"), make_entity("b", "B")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.grh_b = make_user("grhb@esa.test", [("GRH", "entity", cls.b)])
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])
        cls.client_co = make_client()

    def emp(self, name, entity=None):
        return make_employee(entity or self.a, name)

    def kinds(self, user=None, **kw):
        return [(a.kind, a.level, a.employee.last_name) for a in alerts.upcoming_alerts(user or self.rrh, **kw)]

    def test_default_thresholds(self):
        self.assertEqual(params.get_int_list("contracts.alert_days"), [60, 30, 15])

    def test_levels_follow_thresholds(self):
        for name, days in (("Critique", 10), ("Warning", 25), ("Info", 50)):
            make_contract(self.emp(name), ctype="cdd", status="active", start=in_days(-200), end=in_days(days), salary=None)
        make_contract(self.emp("Loin"), ctype="cdd", status="active", start=in_days(-200), end=in_days(120), salary=None)  # hors horizon
        self.assertEqual(self.kinds(), [
            ("to_renew", "critical", "Critique"), ("to_renew", "warning", "Warning"), ("to_renew", "info", "Info"),
        ])

    def test_trial_end_cdi_end_and_overdue(self):
        make_contract(self.emp("Essai"), status="active", start=in_days(-80), trial_end=in_days(7), salary=None)
        make_contract(self.emp("Prestation"), ctype="service", status="active", start=in_days(-80), end=in_days(20), salary=None)
        make_contract(self.emp("Echu"), ctype="cdd", status="active", start=in_days(-300), end=in_days(-4), salary=None)
        got = self.kinds()
        self.assertEqual(got[0], ("overdue_contract", "overdue", "Echu"))  # échus d'abord
        self.assertIn(("trial_end", "critical", "Essai"), got)
        self.assertIn(("contract_end", "warning", "Prestation"), got)

    def test_overdue_contract_stays_flagged_until_closed(self):
        c = make_contract(self.emp("Ancien"), ctype="cdd", status="active", start=in_days(-900), end=in_days(-400), salary=None)
        self.assertEqual(self.kinds(), [("overdue_contract", "overdue", "Ancien")])
        services.end_contract(self.rrh, c, ended_on=c.end_date)
        self.assertEqual(self.kinds(), [])

    def test_mission_end_alert(self):
        e = self.emp("Mission")
        services.assign(self.rrh, e, nature="client_mission", client=self.client_co, start_date=in_days(-90), end_date=in_days(12), title="Audit")
        self.assertEqual(self.kinds(), [("mission_end", "critical", "Mission")])

    def test_only_open_contracts_generate_alerts(self):
        for status in ("draft", "ended", "renewed"):
            make_contract(self.emp(status), ctype="cdd", status=status, start=in_days(-100), end=in_days(5), salary=None)
        self.assertEqual(self.kinds(), [])

    def test_alerts_respect_user_scope(self):
        make_contract(self.emp("DeA"), ctype="cdd", status="active", start=in_days(-100), end=in_days(5), salary=None)
        make_contract(self.emp("DeB", self.b), ctype="cdd", status="active", start=in_days(-100), end=in_days(5), salary=None)
        self.assertEqual({k[2] for k in self.kinds(self.grh_b)}, {"DeB"})
        self.assertEqual({k[2] for k in self.kinds(self.rrh)}, {"DeA", "DeB"})
        nobody = make_user("nobody@esa.test")
        self.assertEqual(self.kinds(nobody), [])

    def test_contract_linked_to_two_entities_is_visible_to_both(self):
        make_contract(self.emp("Croisé"), entity=self.a, managing=self.b, ctype="cdd", status="active", start=in_days(-100), end=in_days(5), salary=None)
        self.assertEqual([k[2] for k in self.kinds(self.grh_b)], ["Croisé"])  # entité de gestion B

    def test_counts(self):
        make_contract(self.emp("C1"), ctype="cdd", status="active", start=in_days(-100), end=in_days(5), salary=None)
        make_contract(self.emp("C2"), ctype="cdd", status="active", start=in_days(-100), end=in_days(40), salary=None)
        counts = alerts.alert_counts(self.rrh)
        self.assertEqual((counts["critical"], counts["info"], counts["total"]), (1, 1, 2))

    def test_thresholds_are_configurable_and_validated(self):
        make_contract(self.emp("C1"), ctype="cdd", status="active", start=in_days(-100), end=in_days(40), salary=None)
        self.assertEqual(self.kinds()[0][1], "info")
        core_services.set_parameter(self.sa, "contracts.alert_days", "45, 10")
        self.assertEqual(params.get_int_list("contracts.alert_days"), [45, 10])
        self.assertEqual(self.kinds()[0][1], "warning")  # ≤ 45 (seuil max) → 2 seuils : critique ≤10, sinon intermédiaire = 45
        make_contract(self.emp("C2"), ctype="cdd", status="active", start=in_days(-100), end=in_days(80), salary=None)
        self.assertEqual(len(self.kinds()), 1)  # 80 j > nouveau plus grand seuil
        for bad in ("", "abc", "0", "-5", "400", "30,,x"):
            with self.assertRaises(ValidationError, msg=bad):
                core_services.set_parameter(self.sa, "contracts.alert_days", bad)
        with self.assertRaises(ValidationError):
            core_services.set_parameter(self.sa, "inconnu.cle", "1")
        with self.assertRaises(PermissionDenied):
            core_services.set_parameter(self.rrh, "contracts.alert_days", "30")  # RRH n'a pas access.update

    def test_defaults_documented_for_every_parameter(self):
        for key, (value, description) in DEFAULTS.items():
            params.validate(key, value)
            self.assertTrue(description)
