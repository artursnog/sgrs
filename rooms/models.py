from django.core.validators import MinValueValidator
from django.db import models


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
