from functools import wraps
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied


def administrador_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_administrador:
            raise PermissionDenied('Apenas administradores podem realizar esta operação.')
        return view(request, *args, **kwargs)
    return wrapped
