from django.core.management.base import BaseCommand

from apps.contracts.models import Contract, ContractStatus
from apps.contracts.services import refresh_status


class Command(BaseCommand):
    help = "Aligne les statuts « en cours » / « suspendu » sur les suspensions du jour. À planifier quotidiennement (cron)."

    def handle(self, *args, **opts):
        changed = 0
        for contract in Contract.objects.filter(status__in=[ContractStatus.ACTIVE, ContractStatus.SUSPENDED]).prefetch_related("suspensions"):
            before = contract.status
            refresh_status(contract)
            changed += before != contract.status
        self.stdout.write(self.style.SUCCESS(f"{changed} contrat(s) mis à jour."))
