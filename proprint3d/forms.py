from django import forms
from .models import Category, Product, Quote, QuoteItem

# =====================================================================
# MÓDULO: forms.py
# Propósito: Declarar los formularios para validación y UI de datos.
# =====================================================================

_FIELD_INPUT_CLS = (
    'form-input w-full rounded-xl px-3 py-2 text-sm '
    'bg-white dark:bg-gray-800 text-slate-900 dark:text-white '
    'border border-slate-300 dark:border-gray-600 '
    'placeholder-slate-400 dark:placeholder-gray-400 '
    'shadow-xs focus:outline-none focus:ring-2 focus:ring-cyan-500/20 focus:border-cyan-500 transition-colors'
)
_FIELD_TEXTAREA_CLS = (
    'form-textarea w-full rounded-xl px-3 py-2 text-sm '
    'bg-white dark:bg-gray-800 text-slate-900 dark:text-white '
    'border border-slate-300 dark:border-gray-600 '
    'placeholder-slate-400 dark:placeholder-gray-400 '
    'shadow-xs focus:outline-none focus:ring-2 focus:ring-cyan-500/20 focus:border-cyan-500 transition-colors'
)
_FIELD_CHECKBOX_CLS = (
    'form-checkbox h-5 w-5 text-cyan-600 bg-white dark:bg-gray-800 '
    'border-slate-300 dark:border-gray-600 rounded focus:ring-cyan-500 '
    'focus:ring-offset-white dark:focus:ring-offset-gray-900'
)


class CalculatorForm(forms.Form):
    """
    Formulario NO vinculado a modelo.
    Sirve únicamente para recoger los datos de entrada en la vista
    del administrador y pasarlos a utils/calculator.py.
    """
    weight_grams = forms.FloatField(
        label="Peso del Filamento (g)",
        min_value=0.1,
        widget=forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS})
    )
    hours = forms.IntegerField(
        label="Horas",
        min_value=0,
        initial=0,
        widget=forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS})
    )
    minutes = forms.IntegerField(
        label="Minutos",
        min_value=0,
        max_value=59,
        initial=0,
        widget=forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS})
    )
    other_materials_cost = forms.FloatField(
        label="Otros Materiales (€)",
        min_value=0.0,
        initial=0.0,
        required=False,
        widget=forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS})
    )


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={
            'multiple': True,
            'class': _FIELD_INPUT_CLS
        }))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_file_clean = super().clean
        if isinstance(data, (list, tuple)):
            result = [single_file_clean(d, initial) for d in data]
        else:
            result = [single_file_clean(data, initial)]
        return result


class ProductFromCalcForm(forms.ModelForm):
    """
    Formulario vinculado a Product.
    Se utiliza para el "Botón de Acción Rápida" que guarda el cálculo
    directamente en la base de datos del catálogo.
    """
    new_category = forms.CharField(
        max_length=200,
        required=False,
        label="Nueva(s) Categoría(s)",
        help_text="Añade una o varias separadas por coma (ej: Navidad, Decoración).",
        widget=forms.TextInput(attrs={
            'class': _FIELD_INPUT_CLS,
            'placeholder': 'Ej: Navidad, Decoración'
        })
    )

    categories = forms.ModelMultipleChoiceField(
        queryset=Category.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={
            'class': 'form-checkbox h-4 w-4 text-cyan-600 bg-white dark:bg-gray-800 border-slate-300 dark:border-gray-600 rounded focus:ring-cyan-500'
        })
    )

    gallery_images = MultipleFileField(
        label="Más imágenes (Galería)",
        required=False
    )

    extra_files = MultipleFileField(
        label="Archivos 3D y Tipografías",
        required=False,
        widget=MultipleFileInput(attrs={
            'multiple': True,
            'accept': '.stl,.3mf,.step,.stp,.obj,.zip,.rar,.7z,.ttf,.otf,.woff,.woff2,.svg,.dxf',
            'class': _FIELD_INPUT_CLS,
        })
    )

    fidget_type = forms.MultipleChoiceField(
        choices=Product.FIDGET_TYPE_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'w-4 h-4 text-violet-600 rounded border-gray-300 dark:border-gray-600 focus:ring-violet-500'}),
    )
    fidget_noise_level = forms.MultipleChoiceField(
        choices=Product.FIDGET_NOISE_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'w-4 h-4 text-violet-600 rounded border-gray-300 dark:border-gray-600 focus:ring-violet-500'}),
    )
    fidget_use_case = forms.MultipleChoiceField(
        choices=Product.FIDGET_USE_CASE_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'w-4 h-4 text-violet-600 rounded border-gray-300 dark:border-gray-600 focus:ring-violet-500'}),
    )
    fidget_focus_goal = forms.MultipleChoiceField(
        choices=Product.FIDGET_FOCUS_GOAL_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'w-4 h-4 text-violet-600 rounded border-gray-300 dark:border-gray-600 focus:ring-violet-500'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['description'].required = False
        if self.instance and self.instance.pk:
            for fname in ('fidget_type', 'fidget_noise_level', 'fidget_use_case', 'fidget_focus_goal'):
                raw = getattr(self.instance, fname, '') or ''
                self.initial[fname] = [v.strip() for v in raw.split(',') if v.strip()]

    def clean_fidget_type(self):
        return ','.join(self.cleaned_data.get('fidget_type') or [])

    def clean_fidget_noise_level(self):
        return ','.join(self.cleaned_data.get('fidget_noise_level') or [])

    def clean_fidget_use_case(self):
        return ','.join(self.cleaned_data.get('fidget_use_case') or [])

    def clean_fidget_focus_goal(self):
        return ','.join(self.cleaned_data.get('fidget_focus_goal') or [])

    def clean(self):
        cleaned = super().clean()
        desc = (cleaned.get('description') or '').strip()
        is_pack = bool(cleaned.get('is_pack'))
        is_active = bool(cleaned.get('is_active'))
        # Permitir guardar borradores / pendientes / ocultos sin descripción completa hasta publicar
        if not desc and not is_pack and is_active:
            self.add_error('description', 'Este campo es obligatorio para publicar en el catálogo.')
        return cleaned

    class Meta:
        model = Product
        fields = ['title', 'is_pack', 'categories', 'new_category', 'description', 'price', 'is_on_sale', 'sale_price', 'is_active', 'weight_grams', 'print_time_hours', 'print_time_minutes', 'extra_costs', 'dimensions', 'makerworld_url', 'wallapop_ad_title', 'wallapop_ad_text', 'vinted_ad_title', 'vinted_ad_text', 'fidget_type', 'fidget_noise_level', 'fidget_use_case', 'fidget_focus_goal', 'main_image', 'model_file']
        widgets = {
            'title': forms.TextInput(attrs={'class': _FIELD_INPUT_CLS}),
            'is_pack': forms.CheckboxInput(attrs={'class': 'hidden', 'id': 'id_is_pack'}),
            'description': forms.Textarea(attrs={'class': _FIELD_TEXTAREA_CLS, 'rows': 3, 'required': False}),
            'price': forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS, 'step': '0.01'}),
            'is_on_sale': forms.CheckboxInput(attrs={'class': _FIELD_CHECKBOX_CLS, 'required': False}),
            'is_active': forms.CheckboxInput(attrs={'class': _FIELD_CHECKBOX_CLS, 'required': False}),
            'sale_price': forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS, 'step': '0.01', 'required': False}),
            'weight_grams': forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS, 'required': False}),
            'print_time_hours': forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS, 'step': '0.1', 'required': False}),
            'print_time_minutes': forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS, 'required': False}),
            'extra_costs': forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS, 'step': '0.01', 'required': False}),
            'dimensions': forms.TextInput(attrs={'class': _FIELD_INPUT_CLS, 'required': False}),
            'makerworld_url': forms.URLInput(attrs={'class': _FIELD_INPUT_CLS, 'required': False}),
            'wallapop_ad_title': forms.TextInput(attrs={
                'class': _FIELD_INPUT_CLS,
                'required': False,
                'placeholder': 'Título del anuncio en Wallapop...'
            }),
            'wallapop_ad_text': forms.Textarea(attrs={
                'class': _FIELD_TEXTAREA_CLS,
                'rows': 4,
                'required': False,
                'placeholder': 'Descripción del anuncio para copiar y pegar en Wallapop...'
            }),
            'vinted_ad_title': forms.TextInput(attrs={
                'class': _FIELD_INPUT_CLS,
                'required': False,
                'placeholder': 'Título del anuncio en Vinted...'
            }),
            'vinted_ad_text': forms.Textarea(attrs={
                'class': _FIELD_TEXTAREA_CLS,
                'rows': 4,
                'required': False,
                'placeholder': 'Descripción del anuncio para copiar y pegar en Vinted...'
            }),
            'main_image': forms.FileInput(attrs={'class': _FIELD_INPUT_CLS, 'required': False}),
            'model_file': forms.FileInput(attrs={'class': _FIELD_INPUT_CLS, 'required': False, 'accept': '.stl,.3mf,.step,.stp,.obj,.zip,.rar,.7z,.ttf,.otf,.woff,.woff2'}),
        }


class ScraperForm(forms.Form):
    """
    Formulario simple para pegar la URL de MakerWorld.
    """
    url = forms.URLField(
        label="URL de MakerWorld",
        required=True,
        widget=forms.URLInput(attrs={
            'class': _FIELD_INPUT_CLS,
            'placeholder': 'https://makerworld.com/en/models/...'
        })
    )


class QuoteForm(forms.ModelForm):
    """
    Formulario para crear/editar la cabecera de un Presupuesto.
    """
    class Meta:
        model = Quote
        fields = ['client_name', 'client_contact', 'notes', 'include_tax', 'tax_name', 'tax_percentage']
        widgets = {
            'client_name': forms.TextInput(attrs={'class': _FIELD_INPUT_CLS}),
            'client_contact': forms.TextInput(attrs={'class': _FIELD_INPUT_CLS}),
            'notes': forms.Textarea(attrs={'class': _FIELD_TEXTAREA_CLS, 'rows': 3}),
            'include_tax': forms.CheckboxInput(attrs={'class': _FIELD_CHECKBOX_CLS, 'id': 'include-tax-checkbox'}),
            'tax_name': forms.TextInput(attrs={'class': _FIELD_INPUT_CLS, 'id': 'tax-name-input'}),
            'tax_percentage': forms.NumberInput(attrs={'class': _FIELD_INPUT_CLS, 'step': '0.01', 'id': 'tax-percent-input'}),
        }
