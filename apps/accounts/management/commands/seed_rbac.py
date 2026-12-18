from django.core.management.base import BaseCommand

from apps.accounts.seed import ensure_roles, sync_permissions


class Command(BaseCommand):
    help = "Synchronise le catalogue de permissions et crée les rôles par défaut manquants (sans écraser l'existant)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset-role", action="append", default=[], metavar="CODE",
            help="Réinitialise explicitement un rôle à ses permissions par défaut (peut être répété).",
        )

    def handle(self, *args, **opts):
        n = sync_permissions()
        touched = ensure_roles(reset=tuple(opts["reset_role"]))
        self.stdout.write(self.style.SUCCESS(f"Permissions créées : {n} ; rôles créés/réinitialisés : {', '.join(touched) or 'aucun'}"))
