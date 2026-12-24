from django import template
from django.forms import CheckboxInput, Select, SelectMultiple

register = template.Library()


@register.filter
def bs(field):
    """Rend un champ de formulaire avec les classes Bootstrap adaptées."""
    widget = field.field.widget
    if isinstance(widget, CheckboxInput):
        cls = "form-check-input"
    elif isinstance(widget, (Select, SelectMultiple)):
        cls = "form-select"
    else:
        cls = "form-control"
    if field.errors:
        cls += " is-invalid"
    return field.as_widget(attrs={"class": cls})


@register.simple_tag
def has_module(modules, code):
    return code in modules


@register.simple_tag
def qs(request):
    """Chaîne de requête courante sans ``page``, prête à être suivie de ``page=N`` (``a=1&b=2&``)."""
    params = request.GET.copy()
    params.pop("page", None)
    encoded = params.urlencode()
    return f"{encoded}&" if encoded else ""


@register.filter
def dict_get(mapping, key):
    return mapping.get(key)
