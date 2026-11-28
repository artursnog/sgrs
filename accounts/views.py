from django.contrib import messages
from django.contrib.auth import logout, update_session_auth_hash
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from bookings.services import encerrar_reservas_futuras
from core.permissions import administrador_required

from .forms import UsuarioCreateForm, UsuarioUpdateForm
from .models import Usuario


@administrador_required
@require_http_methods(["GET"])
def user_list(request):
    users = Usuario.objects.all()
    return render(request, "accounts/user_list.html", {
        "page_obj": Paginator(users, 20).get_page(request.GET.get("page")),
    })


@administrador_required
@require_http_methods(["GET", "POST"])
def user_create(request):
    form = UsuarioCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                form.save()
        except IntegrityError:
            form.add_error("email", "Já existe um usuário com este e-mail.")
        else:
            messages.success(request, "Usuário cadastrado com sucesso.")
            return redirect("accounts:user_list")
    return render(request, "accounts/user_form.html", {"form": form, "titulo": "Novo usuário"})


@administrador_required
@require_http_methods(["GET", "POST"])
def user_update(request, pk):
    user = get_object_or_404(Usuario, pk=pk)
    estava_ativo = user.esta_ativo  # lido antes do formulário aplicar os valores novos
    form = UsuarioUpdateForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                updated_user = form.save()
                encerradas = 0
                if estava_ativo and not updated_user.esta_ativo:
                    # Mesma transação: ou a conta é desativada e a agenda liberada, ou nada muda.
                    encerradas = encerrar_reservas_futuras(actor=request.user, usuario=updated_user, motivo="conta do responsável desativada.")
        except IntegrityError:
            form.add_error("email", "Já existe um usuário com este e-mail.")
        else:
            messages.success(request, "Usuário atualizado com sucesso." + (f" {encerradas} reserva(s) futura(s) desta conta foram encerradas e os horários liberados." if encerradas else ""))
            if request.user.pk == updated_user.pk:
                if not updated_user.esta_ativo:
                    logout(request)
                    return redirect("login")
                update_session_auth_hash(request, updated_user)
                if not updated_user.is_administrador:
                    return redirect("/")
            return redirect("accounts:user_list")
    return render(request, "accounts/user_form.html", {"form": form, "titulo": "Editar usuário"})
