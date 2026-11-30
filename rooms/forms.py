from django import forms
from django.utils import timezone

from bookings import horarios
from bookings.forms import ConfirmaEncerramentoMixin
from core.forms import BootstrapFormMixin, DataField

from .models import Equipamento, Interdicao, Sala


class AvailabilityForm(BootstrapFormMixin, forms.Form):
    data = DataField(label="Data")
    turno = forms.ChoiceField(label="Turno", required=False, choices=[("", "Dia inteiro")] + horarios.TURNOS)
    bloco = forms.ChoiceField(label="Bloco", required=False)
    sala = forms.ModelChoiceField(label="Sala", queryset=Sala.objects.all(), required=False, empty_label="Todas as salas")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["bloco"].choices = [("", "Todos os blocos")] + [(value, value) for value in Sala.objects.order_by("bloco").values_list("bloco", flat=True).distinct()]

    @staticmethod
    def defaults():
        return {"data": timezone.localdate().isoformat(), "turno": ""}


class SalaForm(ConfirmaEncerramentoMixin, BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Sala
        fields = ["nome", "bloco", "capacidade", "descricao", "situacao"]
        widgets = {"descricao": forms.Textarea(attrs={"rows": 3})}
        help_texts = {"situacao": "Indisponível fecha a sala por tempo indeterminado. Para fechar só alguns dias (ex.: manutenção), use “Interditar por um período” na página da sala."}

    def reservas_afetadas(self, cleaned):
        # Só quando a sala estava disponível e passa a indisponível (valor antigo lido do banco).
        if not self.instance.pk or cleaned.get("situacao") != Sala.Situacao.INDISPONIVEL:
            return None
        if Sala.objects.filter(pk=self.instance.pk, situacao=Sala.Situacao.INDISPONIVEL).exists():
            return None
        from bookings.services import reservas_futuras

        return reservas_futuras(sala=self.instance)


class InterdicaoForm(ConfirmaEncerramentoMixin, BootstrapFormMixin, forms.ModelForm):
    pede_motivo = False  # o motivo da interdição já é um campo obrigatório

    data_inicio = DataField(label="Primeiro dia")
    data_fim = DataField(label="Último dia")

    class Meta:
        model = Interdicao
        fields = ["data_inicio", "data_fim", "motivo"]

    def __init__(self, *args, sala, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.sala = sala
        for campo in ("data_inicio", "data_fim"):
            self.fields[campo].widget.attrs["data-min"] = timezone.localdate().isoformat()

    def reservas_afetadas(self, cleaned):
        inicio, fim = cleaned.get("data_inicio"), cleaned.get("data_fim")
        if not inicio or not fim or fim < inicio:
            return None
        from bookings.services import reservas_futuras

        return reservas_futuras(sala=self.instance.sala, data_inicio=inicio, data_fim=fim)


class EquipamentoForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Equipamento
        fields = ["nome", "quantidade", "estado_conservacao"]
