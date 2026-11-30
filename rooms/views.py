from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.views.decorators.http import require_http_methods
from django.db import DatabaseError, transaction
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from bookings import horarios
from bookings.services import encerrar_reservas_futuras, interditar_sala
from core.permissions import administrador_required

from .forms import AvailabilityForm, EquipamentoForm, InterdicaoForm, SalaForm
from .models import Equipamento, Interdicao, Sala


@login_required
def availability(request):
    try:
        return _availability(request)
    except DatabaseError:
        return render(request, "rooms/unavailable.html", status=503)


def _availability(request):
    # An invalid query never produces a misleading "free" availability result.
    form = AvailabilityForm(request.GET if request.GET else AvailabilityForm.defaults())
    results, blocos, counts = [], [], {"livres": 0, "ocupadas": 0, "indisponiveis": 0}
    search_query, turnos = "", []
    if form.is_valid():
        from bookings.models import Reserva

        filters = form.cleaned_data
        rooms = Sala.objects.all()
        if filters["bloco"]:
            rooms = rooms.filter(bloco=filters["bloco"])
        if filters["sala"]:
            rooms = rooms.filter(pk=filters["sala"].pk)
        rooms = list(rooms)
        # Colunas: os blocos da UFERSA do turno escolhido (ou do dia inteiro).
        blocos = [bloco for bloco in horarios.BLOCOS if not filters["turno"] or bloco.turno == filters["turno"]]
        turnos = [{"nome": nome, "codigo": codigo, "colunas": sum(1 for b in blocos if b.turno == codigo)} for codigo, nome in horarios.TURNOS]
        turnos = [turno for turno in turnos if turno["colunas"]]
        inicio, fim = blocos[0].inicio, blocos[-1].fim
        occupied = {}
        # This public projection deliberately excludes the responsible user's identity.
        reservations = Reserva.objects.filter(sala_id__in=[room.pk for room in rooms], data=filters["data"], status="ATIVA", horario_inicio__lt=fim, horario_fim__gt=inicio).values_list("sala_id", "horario_inicio", "horario_fim")
        for room_id, start, end in reservations:
            occupied.setdefault(room_id, []).append((start, end))
        interditadas = {i.sala_id: i for i in Interdicao.objects.filter(sala__in=rooms, data_inicio__lte=filters["data"], data_fim__gte=filters["data"])}
        # Blocos de hoje que já começaram não podem mais ser reservados.
        agora = timezone.localtime()
        encerrado = lambda bloco: filters["data"] < agora.date() or (filters["data"] == agora.date() and bloco.inicio < agora.time())
        search_query = urlencode({"data": filters["data"].isoformat(), "turno": filters["turno"], "bloco": filters["bloco"]})
        for room in rooms:
            intervals = occupied.get(room.pk, [])
            ocupados = set(horarios.ocupados(intervals))
            fechada = room.situacao == "INDISPONIVEL" or room.pk in interditadas
            status = "INDISPONIVEL" if fechada else "OCUPADO" if ocupados else "LIVRE"
            counts[{"LIVRE": "livres", "OCUPADO": "ocupadas", "INDISPONIVEL": "indisponiveis"}[status]] += 1
            cells = []
            for bloco in blocos:
                if fechada:
                    cell_status = "INDISPONIVEL"
                elif bloco.codigo in ocupados:
                    cell_status = "OCUPADO"
                else:
                    cell_status = "ENCERRADO" if encerrado(bloco) else "LIVRE"
                cells.append({"bloco": bloco, "status": cell_status})
            results.append({"sala": room, "status": status, "cells": cells, "interdicao": interditadas.get(room.pk)})
    return render(request, "rooms/availability.html", {
        "form": form, "resultados": results, "blocos": blocos, "turnos": turnos, "counts": counts,
        "search_query": search_query, "consulta_valida": form.is_valid(),
        "data_iso": form.cleaned_data["data"].isoformat() if form.is_valid() else "",
    })


@login_required
def room_detail(request, pk):
    room = get_object_or_404(Sala.objects.prefetch_related("equipamentos"), pk=pk)
    # Preserve only the known filter keys, and escape them when rendering the URL.
    query = urlencode({key: request.GET[key] for key in ("data", "turno", "bloco") if key in request.GET})
    interdicoes = room.interdicoes.filter(data_fim__gte=timezone.localdate())
    return render(request, "rooms/room_detail.html", {"sala": room, "search_query": query, "interdicoes": interdicoes})


@administrador_required
@require_http_methods(["GET", "POST"])
def room_block(request, pk):
    """Interdição por período: só as reservas desses dias são canceladas."""
    room = get_object_or_404(Sala, pk=pk)
    form = InterdicaoForm(request.POST or None, sala=room)
    if request.method == "POST" and form.is_valid():
        try:
            interdicao, encerradas = interditar_sala(actor=request.user, sala=room, **{k: form.cleaned_data[k] for k in ("data_inicio", "data_fim", "motivo")})
        except ValidationError as error:
            for field, errors in getattr(error, "message_dict", {None: error.messages}).items():
                form.add_error(field if field in form.fields else None, errors)
        else:
            aviso = f" {encerradas} reserva(s) desse período foram encerradas e os responsáveis avisados." if encerradas else ""
            messages.success(request, f"Sala interditada {interdicao.periodo}.{aviso}")
            return redirect("rooms:room_detail", pk=room.pk)
    return render(request, "rooms/form.html", {"form": form, "titulo": "Interditar por um período", "sala": room,
                                               "intro": "A sala fica fechada só nesses dias. Reservas de outras datas continuam valendo."})


@administrador_required
@require_http_methods(["POST"])
def room_unblock(request, pk):
    """Encerra a interdição antes do prazo. Reservas já canceladas continuam canceladas."""
    interdicao = get_object_or_404(Interdicao, pk=pk)
    sala_pk = interdicao.sala_id
    interdicao.delete()
    messages.success(request, "Interdição removida. A sala volta a aceitar reservas nesses dias; as reservas canceladas não são restauradas.")
    return redirect("rooms:room_detail", pk=sala_pk)


@administrador_required
def room_list(request):
    return render(request, "rooms/room_list.html", {"salas": Sala.objects.all()})


@administrador_required
def room_create(request):
    form = SalaForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        room = form.save()
        messages.success(request, "Sala cadastrada com sucesso.")
        return redirect("rooms:room_detail", pk=room.pk)
    return render(request, "rooms/form.html", {"form": form, "titulo": "Cadastrar sala", "cancel_url": "rooms:room_list"})


@administrador_required
def room_update(request, pk):
    room = get_object_or_404(Sala, pk=pk)
    estava_disponivel = room.situacao == Sala.Situacao.DISPONIVEL  # antes do formulário aplicar os valores novos
    form = SalaForm(request.POST or None, instance=room)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            room = form.save()
            encerradas = 0
            if estava_disponivel and room.situacao == Sala.Situacao.INDISPONIVEL:
                motivo = form.cleaned_data.get("motivo_encerramento", "").strip()
                encerradas = encerrar_reservas_futuras(actor=request.user, sala=room, motivo=f"sala indisponível — {motivo}" if motivo else "sala indisponível")
        messages.success(request, "Sala atualizada com sucesso." + (f" {encerradas} reserva(s) futura(s) foram encerradas e os responsáveis avisados." if encerradas else ""))
        return redirect("rooms:room_detail", pk=room.pk)
    return render(request, "rooms/form.html", {"form": form, "titulo": "Editar sala", "sala": room})


@administrador_required
def room_delete(request, pk):
    room = get_object_or_404(Sala, pk=pk)
    if request.method == "POST":
        try:
            room.delete()
        except ProtectedError:
            messages.error(request, "Esta sala possui histórico de reservas e não pode ser excluída. Marque-a como indisponível para impedir novas reservas.")
            return redirect("rooms:room_detail", pk=room.pk)
        messages.success(request, "Sala excluída com sucesso.")
        return redirect("rooms:room_list")
    return render(request, "rooms/confirm_delete.html", {"objeto": room, "sala": room, "tipo": "sala"})


@administrador_required
def equipment_create(request, sala_pk):
    room = get_object_or_404(Sala, pk=sala_pk)
    form = EquipamentoForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        equipment = form.save(commit=False)
        equipment.sala = room
        equipment.save()
        messages.success(request, "Equipamento cadastrado com sucesso.")
        return redirect("rooms:room_detail", pk=room.pk)
    return render(request, "rooms/form.html", {"form": form, "titulo": "Cadastrar equipamento", "sala": room})


@administrador_required
def equipment_update(request, pk):
    equipment = get_object_or_404(Equipamento.objects.select_related("sala"), pk=pk)
    form = EquipamentoForm(request.POST or None, instance=equipment)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Equipamento atualizado com sucesso.")
        return redirect("rooms:room_detail", pk=equipment.sala_id)
    return render(request, "rooms/form.html", {"form": form, "titulo": "Editar equipamento", "sala": equipment.sala})


@administrador_required
def equipment_delete(request, pk):
    equipment = get_object_or_404(Equipamento.objects.select_related("sala"), pk=pk)
    if request.method == "POST":
        room_id = equipment.sala_id
        equipment.delete()
        messages.success(request, "Equipamento excluído com sucesso.")
        return redirect("rooms:room_detail", pk=room_id)
    return render(request, "rooms/confirm_delete.html", {"objeto": equipment, "sala": equipment.sala, "tipo": "equipamento"})
