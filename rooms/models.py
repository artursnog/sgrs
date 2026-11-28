from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class Sala(models.Model):
    class Situacao(models.TextChoices):
        DISPONIVEL = "DISPONIVEL", "Disponível"
        INDISPONIVEL = "INDISPONIVEL", "Indisponível"

    nome = models.CharField("nome", max_length=100)
    bloco = models.CharField("bloco", max_length=50)
    capacidade = models.PositiveIntegerField("capacidade", validators=[MinValueValidator(1)])
    descricao = models.TextField("descrição", blank=True)
    situacao = models.CharField("situação", max_length=12, choices=Situacao.choices, default=Situacao.DISPONIVEL)

    class Meta:
        ordering = ["bloco", "nome", "pk"]
        verbose_name = "sala"
        verbose_name_plural = "salas"
        constraints = [
            models.CheckConstraint(condition=models.Q(capacidade__gt=0), name="sala_capacidade_positiva"),
            models.CheckConstraint(condition=models.Q(situacao__in=["DISPONIVEL", "INDISPONIVEL"]), name="sala_situacao_valida"),
        ]

    def __str__(self):
        return f"{self.nome} · Bloco {self.bloco}"


class Equipamento(models.Model):
    class Estado(models.TextChoices):
        BOM = "BOM", "Bom"
        REGULAR = "REGULAR", "Regular"
        DEFEITUOSO = "DEFEITUOSO", "Defeituoso"
        PESSIMO = "PESSIMO", "Péssimo"

    sala = models.ForeignKey(Sala, on_delete=models.CASCADE, related_name="equipamentos", verbose_name="sala")
    nome = models.CharField("nome", max_length=100)
    quantidade = models.PositiveIntegerField("quantidade", validators=[MinValueValidator(1)])
    estado_conservacao = models.CharField("estado de conservação", max_length=12, choices=Estado.choices, default=Estado.BOM)
    atualizado_em = models.DateTimeField("última atualização", auto_now=True)

    class Meta:
        ordering = ["nome", "pk"]
        verbose_name = "equipamento"
        verbose_name_plural = "equipamentos"
        constraints = [
            models.CheckConstraint(condition=models.Q(quantidade__gt=0), name="equipamento_quantidade_positiva"),
            models.CheckConstraint(condition=models.Q(estado_conservacao__in=["BOM", "REGULAR", "DEFEITUOSO", "PESSIMO"]), name="equipamento_estado_valido"),
        ]

    def __str__(self):
        return f"{self.nome} ({self.quantidade})"


class Interdicao(models.Model):
    """Sala fechada por um período (ex.: manutenção de uma semana).

    Diferente de Sala.situacao = INDISPONIVEL, que fecha por tempo indeterminado,
    a interdição só afeta as reservas entre data_inicio e data_fim (inclusive).
    """

    sala = models.ForeignKey(Sala, on_delete=models.CASCADE, related_name="interdicoes", verbose_name="Sala")
    data_inicio = models.DateField("Primeiro dia")
    data_fim = models.DateField("Último dia")
    motivo = models.CharField("Motivo", max_length=200, help_text="Ex.: manutenção do ar-condicionado. Os responsáveis pelas reservas canceladas recebem este texto.")
    criada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="interdicoes_criadas", verbose_name="Criada por")
    criada_em = models.DateTimeField("Criada em", auto_now_add=True)

    class Meta:
        ordering = ["data_inicio", "pk"]
        verbose_name = "Interdição"
        verbose_name_plural = "Interdições"
        constraints = [models.CheckConstraint(condition=Q(data_fim__gte=F("data_inicio")), name="interdicao_fim_apos_inicio")]

    def __str__(self):
        return f"{self.sala} interditada de {self.data_inicio:%d/%m/%Y} a {self.data_fim:%d/%m/%Y}"

    @property
    def periodo(self):
        if self.data_inicio == self.data_fim:
            return f"em {self.data_inicio:%d/%m/%Y}"
        return f"de {self.data_inicio:%d/%m/%Y} a {self.data_fim:%d/%m/%Y}"

    def clean(self):
        super().clean()
        if self.data_inicio and self.data_fim and self.data_fim < self.data_inicio:
            raise ValidationError({"data_fim": "O último dia não pode ser antes do primeiro."})
        if self.data_inicio and not self.pk and self.data_inicio < timezone.localdate():
            raise ValidationError({"data_inicio": "A interdição não pode começar no passado."})

    @classmethod
    def vigente(cls, sala_id, data):
        """A interdição que cobre essa sala nessa data, ou None."""
        return cls.objects.filter(sala_id=sala_id, data_inicio__lte=data, data_fim__gte=data).first()
