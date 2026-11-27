from datetime import time

from django import forms
from django.utils import timezone

from core.forms import BootstrapFormMixin

from .models import Equipamento, Sala


class AvailabilityForm(BootstrapFormMixin, forms.Form):
    data = forms.DateField(label="Data", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), input_formats=["%Y-%m-%d"])
    horario_inicio = forms.TimeField(label="Início", widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    horario_fim = forms.TimeField(label="Término", widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    bloco = forms.ChoiceField(label="Bloco", required=False)
    sala = forms.ModelChoiceField(label="Sala", queryset=Sala.objects.all(), required=False, empty_label="Todas as salas")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["bloco"].choices = [("", "Todos os blocos")] + [(value, value) for value in Sala.objects.order_by("bloco").values_list("bloco", flat=True).distinct()]

    def clean(self):
        data = super().clean()
        inicio, fim = data.get("horario_inicio"), data.get("horario_fim")
        if inicio is not None and fim is not None and fim <= inicio:
            self.add_error("horario_fim", "O horário de término deve ser posterior ao início.")
        return data

    @staticmethod
    def defaults():
        return {"data": timezone.localdate().isoformat(), "horario_inicio": time(8).isoformat(timespec="minutes"), "horario_fim": time(18).isoformat(timespec="minutes")}


class SalaForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Sala
        fields = ["nome", "bloco", "capacidade", "descricao", "situacao"]
        widgets = {"descricao": forms.Textarea(attrs={"rows": 3})}


class EquipamentoForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Equipamento
        fields = ["nome", "quantidade", "estado_conservacao"]
