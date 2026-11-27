from django import forms


class BootstrapFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            css = 'form-check-input' if isinstance(widget, forms.CheckboxInput) else ('form-select' if isinstance(widget, forms.Select) else 'form-control')
            widget.attrs['class'] = f"{widget.attrs.get('class', '')} {css}".strip()
            if field.required:
                widget.attrs['required'] = True
