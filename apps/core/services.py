"""Services métier de l'organisation : toutes les écritures sur entités et départements passent ici."""
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.accounts import rbac

from .models import Department, Entity


def _apply(instance, fields):
    for name, value in fields.items():
        setattr(instance, name, value)
    instance.full_clean()
    instance.save()
    return instance


# --- Entités -------------------------------------------------------------------------------------------------------

@transaction.atomic
def create_entity(actor, **fields):
    rbac.require(actor, "entities.create")
    return _apply(Entity(), fields)


@transaction.atomic
def update_entity(actor, entity, **fields):
    rbac.require(actor, "entities.update", entity)
    return _apply(entity, fields)


@transaction.atomic
def archive_entity(actor, entity):
    """Archive une entité. Refusé tant qu'elle porte des départements actifs (les employés et contrats seront contrôlés dès 3b)."""
    rbac.require(actor, "entities.archive", entity)
    if entity.departments.exists():
        raise ValidationError("Archivez ou déplacez d'abord les départements de cette entité.")
    entity.archive()
    return entity


@transaction.atomic
def restore_entity(actor, entity):
    rbac.require(actor, "entities.archive", entity)
    entity.restore()
    return entity


# --- Départements ---------------------------------------------------------------------------------------------------

@transaction.atomic
def create_department(actor, **fields):
    dept = Department(**{k: v for k, v in fields.items() if k in ("entity", "parent", "name", "kind")})
    rbac.require(actor, "entities.create", dept)
    dept.full_clean()
    dept.save()
    return dept


@transaction.atomic
def update_department(actor, dept, **fields):
    rbac.require(actor, "entities.update", dept)
    new_entity = fields.get("entity", dept.entity)
    if new_entity.pk != dept.entity_id and dept.children.exists():
        raise ValidationError("Déplacez ou archivez d'abord les sous-services avant de changer d'entité.")
    _apply(dept, fields)
    rbac.require(actor, "entities.update", dept)  # le nouveau périmètre doit lui aussi être autorisé
    return dept


@transaction.atomic
def archive_department(actor, dept):
    rbac.require(actor, "entities.archive", dept)
    if dept.children.exists():
        raise ValidationError("Ce département contient des sous-services actifs.")
    dept.archive()
    return dept


@transaction.atomic
def restore_department(actor, dept):
    rbac.require(actor, "entities.archive", dept)
    if dept.entity.is_archived:
        raise ValidationError("Restaurez d'abord l'entité.")
    dept.restore()
    return dept


# --- Clients --------------------------------------------------------------------------------------------------------

from .models import Client, ClientContact  # noqa: E402


@transaction.atomic
def create_client(actor, **fields):
    rbac.require(actor, "clients.create")
    return _apply(Client(), fields)


@transaction.atomic
def update_client(actor, client, **fields):
    rbac.require(actor, "clients.update", client)
    return _apply(client, fields)


@transaction.atomic
def archive_client(actor, client):
    """Archive un client. Le contrôle des missions et contrats actifs sera ajouté avec le module portage (4d)."""
    rbac.require(actor, "clients.archive", client)
    client.archive()
    return client


@transaction.atomic
def restore_client(actor, client):
    rbac.require(actor, "clients.archive", client)
    client.restore()
    return client


@transaction.atomic
def save_contact(actor, client, contact=None, **fields):
    rbac.require(actor, "clients.update", client)
    contact = contact or ClientContact(client=client)
    if contact.pk and contact.client_id != client.pk:
        raise ValidationError("Ce contact n'appartient pas à ce client.")
    _apply(contact, fields)
    if contact.is_primary:  # un seul contact principal par client
        for other in client.contacts.exclude(pk=contact.pk).filter(is_primary=True):
            other.is_primary = False
            other.save(update_fields=["is_primary", "updated_at"])
    return contact


@transaction.atomic
def archive_contact(actor, contact):
    rbac.require(actor, "clients.update", contact.client)
    contact.archive()


# --- Paramètres globaux ----------------------------------------------------------------------------------------------

from . import params  # noqa: E402
from .models import GlobalParameter  # noqa: E402


@transaction.atomic
def set_parameter(actor, key, value):
    """Enregistre un paramètre global (créé au premier changement). Réservé à l'administration des accès."""
    rbac.require(actor, "access.update")
    value = str(value).strip()
    params.validate(key, value)
    param = GlobalParameter.all_objects.filter(key=key).first() or GlobalParameter(key=key)
    param.value = value
    param.description = params.DEFAULTS[key][1]
    param.archived_at = None
    param.full_clean()
    param.save()
    return param


# --- Circuits d'approbation ---------------------------------------------------------------------------------------

from .models import ApprovalStep  # noqa: E402


@transaction.atomic
def update_approval_step(actor, step, *, role_codes, include_direct_manager, is_active):
    """Modifie les approbateurs d'une étape. Un circuit actif garde au moins une étape active et chaque étape active un approbateur."""
    from apps.accounts.models import Role

    rbac.require(actor, "access.update")
    role_codes = sorted({c for c in role_codes if c})
    known = set(Role.objects.filter(code__in=role_codes).values_list("code", flat=True))
    if set(role_codes) - known:
        raise ValidationError(f"Rôles inconnus : {', '.join(sorted(set(role_codes) - known))}")
    if is_active and not role_codes and not include_direct_manager:
        raise ValidationError("Une étape active doit avoir au moins un rôle ou le supérieur direct comme approbateur.")
    others_active = step.flow.steps.filter(is_active=True).exclude(pk=step.pk).exists()
    if not is_active and not others_active:
        raise ValidationError("Un circuit doit conserver au moins une étape active.")
    step.role_codes, step.include_direct_manager, step.is_active = role_codes, include_direct_manager, is_active
    step.save()
    return step
