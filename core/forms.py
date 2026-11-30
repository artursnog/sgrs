from datetime import date

from django import forms


class BootstrapFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxSelectMultiple):
                continue  # grupo de caixas: estilo no template; "required" exigiria marcar todas
            css = 'form-check-input' if isinstance(widget, forms.CheckboxInput) else ('form-select' if isinstance(widget, forms.Select) else 'form-control')
            widget.attrs['class'] = f"{widget.attrs.get('class', '')} {css}".strip()
            if field.required:
                widget.attrs['required'] = True


class DataInput(forms.DateInput):
    """Data sempre em dd/mm/aaaa.

    O <input type="date"> segue o idioma do navegador e pode aparecer como
    mês/dia/ano. Links internos (?data=2026-11-28) continuam em ISO, então
    um texto ISO vindo da URL também é exibido como dd/mm/aaaa.
    """

    input_type = 'text'

    def __init__(self, attrs=None):
        base = {'placeholder': 'dd/mm/aaaa', 'inputmode': 'numeric', 'maxlength': '10', 'autocomplete': 'off', 'data-calendario': ''}
        super().__init__({**base, **(attrs or {})}, format='%d/%m/%Y')

    def format_value(self, value):
        if isinstance(value, str):
            try:
                value = date.fromisoformat(value)
            except ValueError:
                return value  # o que a pessoa digitou volta como está, para corrigir
        return super().format_value(value)


class DataField(forms.DateField):
    widget = DataInput
    # dd/mm/aaaa é o formato da tela; ISO é aceito por causa dos links internos.
    input_formats = ['%d/%m/%Y', '%d%m%Y', '%Y-%m-%d']
    default_error_messages = {'invalid': 'Informe a data no formato dd/mm/aaaa, por exemplo 28/11/2026.'}
