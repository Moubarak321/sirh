import datetime

from django.core.management.base import BaseCommand, CommandError

from apps.leaves.services import accrue_month


class Command(BaseCommand):
    help = "Crédite les congés acquis d'un mois (par défaut : le mois précédent). Idempotent ; à planifier le 1er de chaque mois."

    def add_arguments(self, parser):
        parser.add_argument("--month", help="AAAA-MM (défaut : mois précédent)")
        parser.add_argument("--from-month", help="Rattrapage : AAAA-MM de départ jusqu'au mois précédent")

    def handle(self, *args, **opts):
        today = datetime.date.today()
        last = (today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
        try:
            if opts["from_month"]:
                y, m = map(int, opts["from_month"].split("-"))
                months, cur = [], datetime.date(y, m, 1)
                while cur <= last:
                    months.append(cur)
                    cur = (cur + datetime.timedelta(days=32)).replace(day=1)
            elif opts["month"]:
                y, m = map(int, opts["month"].split("-"))
                months = [datetime.date(y, m, 1)]
            else:
                months = [last]
        except ValueError as exc:
            raise CommandError("Format attendu : AAAA-MM") from exc
        for period in months:
            self.stdout.write(f"{period:%Y-%m} : {accrue_month(period)} crédit(s)")
