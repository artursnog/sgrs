from datetime import datetime, timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render

from core.permissions import administrador_required

from .forms import AvailabilityForm, EquipamentoForm, SalaForm
from .models import Equipamento, Sala


@login_required
def availability(request):
    try:
        return _availability(request)
    except DatabaseError:
        return render(request, "rooms/unavailable.html", status=503)


def _availability(request):
    # An invalid query never produces a misleading "free" availability result.
    form = AvailabilityForm(request.GET if request.GET else AvailabilityForm.defaults())
    results, slots, counts = [], [], {"livres": 0, "ocupadas": 0, "indisponiveis": 0}
    search_query = ""
    if form.is_valid():
        from bookings.models import Reserva

        filters = form.cleaned_data
        rooms = Sala.objects.all()
        if filters["bloco"]:
            rooms = rooms.filter(bloco=filters["bloco"])
        if filters["sala"]:
            rooms = rooms.filter(pk=filters["sala"].pk)
        rooms = list(rooms)
        inicio, fim = filters["horario_inicio"], filters["horario_fim"]
        occupied = {}
        # This public projection deliberately excludes the responsible user's identity.
        reservations = Reserva.objects.filter(sala_id__in=[room.pk for room in rooms], data=filters["data"], status="ATIVA", horario_inicio__lt=fim, horario_fim__gt=inicio).values_list("sala_id", "horario_inicio", "horario_fim")
        for room_id, start, end in reservations:
            occupied.setdefault(room_id, []).append((start, end))
        cursor = datetime.combine(filters["data"], inicio)
        end_of_query = datetime.combine(filters["data"], fim)
        while cursor < end_of_query:
            next_cursor = min(cursor + timedelta(minutes=30), end_of_query)
            slots.append({"inicio": cursor.time(), "fim": next_cursor.time()})
            cursor = next_cursor
        search_query = urlencode({"data": filters["data"].isoformat(), "horario_inicio": inicio.isoformat(timespec="minutes"), "horario_fim": fim.isoformat(timespec="minutes"), "bloco": filters["bloco"]})
        for room in rooms:
            intervals = occupied.get(room.pk, [])
            status = "INDISPONIVEL" if room.situacao == "INDISPONIVEL" else "OCUPADO" if intervals else "LIVRE"
            counts[{"LIVRE": "livres", "OCUPADO": "ocupadas", "INDISPONIVEL": "indisponiveis"}[status]] += 1
            cells = []
            for slot in slots:
                cell_status = "INDISPONIVEL" if room.situacao == "INDISPONIVEL" else "OCUPADO" if any(start < slot["fim"] and slot["inicio"] < end for start, end in intervals) else "LIVRE"
                cells.append({**slot, "status": cell_status})
            results.append({"sala": room, "status": status, "cells": cells})
    return render(request, "rooms/availability.html", {"form": form, "resultados": results, "slots": slots, "counts": counts, "search_query": search_query, "consulta_valida": form.is_valid()})


@login_required
def room_detail(request, pk):
    room = get_object_or_404(Sala.objects.prefetch_related("equipamentos"), pk=pk)
    # Preserve only the known filter keys, and escape them when rendering the URL.
    query = urlencode({key: request.GET[key] for key in ("data", "horario_inicio", "horario_fim", "bloco") if key in request.GET})
    return render(request, "rooms/room_detail.html", {"sala": room, "search_query": query})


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
    form = SalaForm(request.POST or None, instance=room)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Sala atualizada com sucesso.")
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
