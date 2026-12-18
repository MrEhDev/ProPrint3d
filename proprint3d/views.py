import os
import io
import csv
import json
import uuid
import decimal
import unicodedata
import re
import datetime
from django.shortcuts import render, get_object_or_404, redirect
from django.http import HttpResponse, JsonResponse, FileResponse, Http404
from django.conf import settings
from django.urls import reverse
from django.db import IntegrityError, transaction
from django.db.models import Q, Max, Sum, F, Count, Case, When, IntegerField
from django.template.loader import render_to_string
from urllib.parse import urlencode
from django.views.decorators.http import require_POST
from django.utils.html import strip_tags

from functools import wraps
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.core.cache import cache
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger

def staff_member_required(view_func):
    """
    Decorador que asegura que el usuario sea staff.
    Si no está autenticado o no es staff, redirige al login personalizado con su parámetro next.
    """
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        if not (request.user.is_authenticated and request.user.is_staff):
            path = request.get_full_path()
            return redirect(f"{reverse('admin_login')}?next={path}")
        return view_func(request, *args, **kwargs)
    return _wrapped_view

# Utilidades PDF
import io

from .models import Category, Product, ProductFile, Quote, QuoteItem, Order, OrderItem, ProductImage, ProductPackItem, Review, Cart, CartItem, Customer, Branch, Filament, TrophyGalleryItem, PublishedCatalog, UserProfile
from .forms import CalculatorForm, ProductFromCalcForm, ScraperForm, QuoteForm
from .utils.calculator import calculate_print_costs
from .utils.scraper import scrape_makerworld
from .utils.reviews_seed import get_verified_reviews
from .utils.correos_rates import (
    calculate_all_correos_options,
    calculate_correos_rate,
    CORREOS_SERVICES,
    PACKAGING_TARE_DEFAULT_GRAMS
)

# =====================================================================
# VISTAS DE AUTENTICACIÓN ADMIN INTEGRADA
# =====================================================================
def admin_login_view(request):
    """
    Inicio de sesión de administradores con el estilo y diseño visual de ProPrint3D.
    Si ya está logueado como staff, redirige directamente al destino o al CRM.
    """
    next_url = request.GET.get('next') or request.POST.get('next') or reverse('crm_dashboard')
    
    if request.user.is_authenticated and request.user.is_staff:
        return redirect(next_url)
        
    error = None
    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        user = authenticate(request, username=username, password=password)
        if user is not None:
            if user.is_staff:
                login(request, user)
                return redirect(next_url)
            else:
                error = "Tu cuenta no tiene privilegios de administración del taller."
        else:
            error = "Usuario o contraseña incorrectos. Verifica tus credenciales."
            
    return render(request, 'admin_login.html', {'error': error, 'next': next_url})

def admin_logout_view(request):
    """Cierra la sesión del administrador y vuelve al catálogo."""
    logout(request)
    return redirect('catalog')

# =====================================================================
# VISTA: catalog_view
# Propósito: Mostrar el catálogo público a los clientes.
# =====================================================================
def _get_filtered_catalog_products(request, category_slug, search_query):
    """Construye el queryset filtrado y ordenado para el catálogo y su búsqueda en vivo."""
    # Manejo de productos activos vs ocultos vs pendientes:
    if category_slug == 'pendientes' and request.user.is_staff:
        products_qs = Product.objects.filter(is_active=False, catalog_status='pending')
    elif category_slug == 'ocultos' and request.user.is_staff:
        products_qs = Product.objects.filter(is_active=False).exclude(catalog_status='pending')
    else:
        products_qs = Product.objects.filter(is_active=True)

    if not request.user.is_staff:
        products_qs = products_qs.exclude(categories__is_private=True).distinct()

    prefetch_fields = ['categories']
    if request.user.is_staff:
        prefetch_fields.append('files')
    products_qs = products_qs.prefetch_related(*prefetch_fields)

    # Filtro por categoría
    if category_slug:
        if category_slug == 'ofertas':
            products_qs = products_qs.filter(is_on_sale=True)
        elif category_slug in ('ocultos', 'pendientes'):
            # Ya filtrado arriba
            pass
        else:
            products_qs = products_qs.filter(categories__slug=category_slug).distinct()

    # Manejo de búsqueda por texto (multi-término) y prioridad de título sobre descripción
    if search_query:
        terms = [term for term in search_query.split() if term]
        for term in terms:
            products_qs = products_qs.filter(
                Q(title__icontains=term) | Q(description__icontains=term)
            )
        all_terms_in_title = Q()
        for term in terms:
            all_terms_in_title &= Q(title__icontains=term)
        products_qs = products_qs.annotate(
            search_rank=Case(
                When(title__icontains=search_query, then=0),
                When(all_terms_in_title, then=1),
                default=2,
                output_field=IntegerField(),
            )
        ).order_by('search_rank', '-created_at')
    else:
        products_qs = products_qs.order_by('-created_at')

    return products_qs


def _paginate_catalog_products(request, products_qs, per_page=40):
    """Pagina el queryset del catálogo manteniendo compatibilidad con páginas fuera de rango."""
    paginator = Paginator(products_qs, per_page)
    page_number = request.GET.get('page')
    try:
        return paginator.page(page_number)
    except PageNotAnInteger:
        return paginator.page(1)
    except EmptyPage:
        return paginator.page(paginator.num_pages)


def catalog_view(request):
    """Renderiza la vista principal pública con productos, filtros y paginación."""
    category_slug = request.GET.get('category', '').strip()
    search_query = request.GET.get('q', '').strip()

    products_qs = _get_filtered_catalog_products(request, category_slug, search_query)
    categories = Category.objects.all() if request.user.is_staff else Category.objects.filter(is_private=False)

    # Conteo de productos ocultos y pendientes para badges de administración (1 sola consulta SQL)
    hidden_count = 0
    pending_count = 0
    if request.user.is_staff:
        status_counts = Product.objects.filter(is_active=False).aggregate(
            pending=Count('id', filter=Q(catalog_status='pending')),
            hidden=Count('id', filter=~Q(catalog_status='pending')),
        )
        pending_count = status_counts.get('pending') or 0
        hidden_count = status_counts.get('hidden') or 0

    # Paginación a 10 filas (en grid de 4 columnas en desktop = 40 piezas por página)
    products = _paginate_catalog_products(request, products_qs, per_page=40)

    context = {
        'products': products,
        'categories': categories,
        'search_query': search_query,
        'category_slug': category_slug,
        'hidden_count': hidden_count,
        'pending_count': pending_count,
        'reviews': get_verified_reviews(limit=10),
    }
    return render(request, 'catalog.html', context)


def catalog_search_api(request):
    """Devuelve sugerencias rápidas y el HTML del grid filtrado para la búsqueda en vivo."""
    category_slug = request.GET.get('category', '').strip()
    search_query = request.GET.get('q', '').strip()

    products_qs = _get_filtered_catalog_products(request, category_slug, search_query)
    products = _paginate_catalog_products(request, products_qs, per_page=40)

    suggestions = []
    if search_query:
        query_params = {}
        if category_slug:
            query_params['category'] = category_slug
        query_params['q'] = search_query
        encoded_qs = urlencode(query_params)

        for product in products_qs[:6]:
            detail_url = reverse('product_detail', kwargs={'slug': product.slug})
            if encoded_qs:
                detail_url = f"{detail_url}?{encoded_qs}"
            has_sale = bool(product.is_on_sale and product.sale_price is not None)
            suggestions.append({
                'id': product.id,
                'title': product.title,
                'slug': product.slug,
                'url': detail_url,
                'image_url': product.main_image.url if product.main_image else '',
                'price': f"{product.price:.2f}",
                'sale_price': f"{product.sale_price:.2f}" if has_sale else None,
                'is_on_sale': has_sale,
                'is_pack': product.is_pack,
                'is_active': product.is_active,
                'categories': [c.name for c in product.categories.all()],
            })

    grid_html = render_to_string(
        'partials/catalog_results.html',
        {
            'products': products,
            'category_slug': category_slug,
            'search_query': search_query,
        },
        request=request,
    )

    return JsonResponse({
        'query': search_query,
        'category': category_slug,
        'total_count': products.paginator.count,
        'suggestions': suggestions,
        'grid_html': grid_html,
    })


# =====================================================================
# VISTA: product_detail_view
# Propósito: Mostrar el detalle de un producto específico.
# =====================================================================

def custom_order_view(request):
    """Muestra el formulario para pedir una pieza personalizada por WhatsApp."""
    return render(request, 'custom_order.html')

def about_view(request):
    """Muestra la página de '¿Quiénes somos?' con información del taller, tecnología y opiniones."""
    reviews = get_verified_reviews(limit=9)
    return render(request, 'about.html', {'reviews': reviews})

def trophies_medals_view(request):
    """
    Landing Page especializada en Trofeos y Medallas Personalizadas en Impresión 3D.
    Optimizada para SEO Local (Granollers, Vallès Oriental, Lliçà d'Amunt) y GEO (IA).
    Incluye galería/muestrario fotográfico independiente sin necesidad de crear productos de tienda.
    """
    reviews = get_verified_reviews(limit=6)
    gallery_items = TrophyGalleryItem.objects.all()

    return render(request, 'trophies_medals.html', {
        'reviews': reviews,
        'gallery_items': gallery_items,
    })


def _split_fidget_csv(raw_val):
    return [v.strip() for v in (raw_val or '').split(',') if v.strip()]


def _infer_fidget_attrs(product):
    """Devuelve listas de metadatos fidget del producto con heurística de respaldo si no están etiquetados."""
    text = f"{product.title or ''} {product.description or ''}".lower()

    ftypes = _split_fidget_csv(product.fidget_type)
    if not ftypes:
        if any(k in text for k in ['click', 'tecla', 'keyboard', 'switch', 'mecánic']):
            ftypes = ['clicker']
        elif any(k in text for k in ['passthrough', 'espiral', 'spiral', 'cone', 'cono', 'ilusión', 'hipnót']):
            ftypes = ['passthrough']
        elif any(k in text for k in ['engranaje', 'gear', 'spinner', 'giro', 'ruleta']):
            ftypes = ['gear_spinner']
        elif any(k in text for k in ['flexi', 'articulad', 'dragón', 'dragon', 'pulpo', 'serpiente', 'gusano']):
            ftypes = ['articulated']
        else:
            ftypes = ['slider']

    noises = _split_fidget_csv(product.fidget_noise_level)
    if not noises:
        if 'clicker' in ftypes:
            noises = ['loud']
        elif 'gear_spinner' in ftypes:
            noises = ['soft']
        else:
            noises = ['silent']

    use_cases = _split_fidget_csv(product.fidget_use_case)
    if not use_cases:
        if any(k in text for k in ['llavero', 'bolsillo', 'mini', 'portátil', 'pocket']):
            use_cases = ['pocket']
        elif any(t in ('passthrough', 'articulated') for t in ftypes):
            use_cases = ['desk']
        else:
            use_cases = ['both']

    goals = _split_fidget_csv(product.fidget_focus_goal)
    if not goals:
        if any(t in ('slider', 'gear_spinner') for t in ftypes):
            goals = ['concentration']
        elif any(t in ('articulated', 'passthrough') for t in ftypes):
            goals = ['stress']
        else:
            goals = ['gift']

    return ftypes, noises, use_cases, goals


def _get_product_fidget_badges(product):
    """Devuelve lista de badges legibles si el producto es un Fidget Toy (por categoría, título o atributos)."""
    is_fidget = bool(
        product.fidget_type
        or product.fidget_noise_level
        or product.fidget_use_case
        or product.fidget_focus_goal
        or any('fidget' in (c.name or '').lower() or 'fidget' in (c.slug or '').lower() for c in product.categories.all())
        or 'fidget' in (product.title or '').lower()
        or 'fidget' in (product.description or '').lower()
    )
    if not is_fidget:
        return []

    ftypes, noises, use_cases, goals = _infer_fidget_attrs(product)
    type_map = {
        'clicker': ('🔘 Clicker mecánico', 'bg-violet-500/10 text-violet-700 dark:text-violet-300 border-violet-500/25'),
        'slider': ('🧲 Slider / Infinito', 'bg-violet-500/10 text-violet-700 dark:text-violet-300 border-violet-500/25'),
        'gear_spinner': ('⚙️ Engranajes / Spinner', 'bg-violet-500/10 text-violet-700 dark:text-violet-300 border-violet-500/25'),
        'articulated': ('🐍 Articulado / Flexi', 'bg-violet-500/10 text-violet-700 dark:text-violet-300 border-violet-500/25'),
        'passthrough': ('🌀 Passthrough / Espiral', 'bg-violet-500/10 text-violet-700 dark:text-violet-300 border-violet-500/25'),
    }
    noise_map = {
        'silent': ('🔇 Silencioso', 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/25'),
        'soft': ('🔉 Ruido suave', 'bg-cyan-500/10 text-cyan-700 dark:text-cyan-300 border-cyan-500/25'),
        'loud': ('🔊 Clicky / Sonoro', 'bg-amber-500/10 text-amber-700 dark:text-amber-300 border-amber-500/25'),
    }
    use_map = {
        'desk': ('🖥️ Escritorio', 'bg-slate-500/10 text-slate-700 dark:text-slate-300 border-slate-500/25'),
        'pocket': ('🎒 De bolsillo', 'bg-slate-500/10 text-slate-700 dark:text-slate-300 border-slate-500/25'),
        'both': ('✨ Escritorio y bolsillo', 'bg-slate-500/10 text-slate-700 dark:text-slate-300 border-slate-500/25'),
    }
    goal_map = {
        'concentration': ('🎯 Concentración', 'bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 border-indigo-500/25'),
        'stress': ('😌 Anti-estrés', 'bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 border-indigo-500/25'),
        'gift': ('🎁 Regalo / Colección', 'bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 border-indigo-500/25'),
    }
    badges = []
    for mapping, keys in [(noise_map, noises), (type_map, ftypes), (use_map, use_cases), (goal_map, goals)]:
        for key in keys:
            if key in mapping:
                label, css = mapping[key]
                badges.append({'label': label, 'css': css})
    return badges


def fidget_toys_view(request):
    """Landing especializada en Fidget Toys 3D con test interactivo recomendador."""
    fidget_qs = (
        Product.objects.filter(
            is_active=True,
            catalog_status='published',
        )
        .exclude(categories__is_private=True)
        .filter(
            Q(categories__slug__icontains='fidget')
            | Q(categories__name__icontains='fidget')
            | ~Q(fidget_type='')
            | ~Q(fidget_noise_level='')
            | ~Q(fidget_use_case='')
            | ~Q(fidget_focus_goal='')
            | Q(title__icontains='fidget')
            | Q(description__icontains='fidget')
        )
        .distinct()
        .prefetch_related('categories')
        .order_by('-created_at')
    )

    fidget_products = []
    for p in fidget_qs:
        ftypes, noises, use_cases, goals = _infer_fidget_attrs(p)
        eff_price = float(p.sale_price if (p.is_on_sale and p.sale_price) else p.price)
        fidget_products.append({
            'id': p.id,
            'title': p.title,
            'slug': p.slug,
            'url': p.get_absolute_url(),
            'image_url': p.main_image.url if p.main_image else None,
            'price': eff_price,
            'original_price': float(p.price),
            'is_on_sale': bool(p.is_on_sale and p.sale_price),
            'description': (p.description or '')[:160],
            'fidget_types': ftypes,
            'noise_levels': noises,
            'use_cases': use_cases,
            'focus_goals': goals,
        })

    fidget_category = Category.objects.filter(
        Q(slug__icontains='fidget') | Q(name__icontains='fidget'),
        is_private=False,
    ).first()

    return render(request, 'fidget_toys.html', {
        'fidget_products': fidget_products,
        'fidget_products_json': json.dumps(fidget_products),
        'fidget_category': fidget_category,
        'reviews': get_verified_reviews(limit=6),
    })

@staff_member_required
def add_trophy_gallery_item_api(request):
    """
    Endpoint para subir una foto directamente al muestrario de trofeos/medallas.
    No requiere crear un producto completo de tienda.
    """
    if request.method == 'POST':
        title = request.POST.get('title', '').strip()
        category_type = request.POST.get('category_type', 'trofeo')
        description = request.POST.get('description', '').strip()
        image = request.FILES.get('image')

        if not title or not image:
            messages.error(request, 'El título y la imagen son obligatorios.')
            return redirect('trophies_medals')

        TrophyGalleryItem.objects.create(
            title=title,
            category_type=category_type,
            description=description,
            image=image
        )
        messages.success(request, f'¡"{title}" añadido a la galería con éxito!')
    return redirect('trophies_medals')

@staff_member_required
def delete_trophy_gallery_item_api(request, item_id):
    """Elimina una foto del muestrario de trofeos/medallas."""
    if request.method == 'POST':
        item = get_object_or_404(TrophyGalleryItem, pk=item_id)
        title = item.title
        if item.image:
            item.image.delete(save=False)
        item.delete()
        messages.success(request, f'Foto "{title}" eliminada de la galería.')
    return redirect('trophies_medals')
def _get_product_manufacturing_files(product):
    """Combina ProductFile con el campo legado model_file sin duplicados."""
    files = list(product.files.all())
    existing_names = {f.file.name for f in files if f.file}
    legacy_file = None
    if product.model_file and product.model_file.name and product.model_file.name not in existing_names:
        legacy_file = product.model_file
    return files, legacy_file


def _save_uploaded_product_files(product, request):
    """Guarda archivos múltiples (3MF, STL, tipografías, etc.) asociados a un producto."""
    created_names = set()
    for uploaded in request.FILES.getlist('extra_files'):
        orig_name = os.path.basename(getattr(uploaded, 'name', '') or '')
        if orig_name:
            created_names.add(orig_name)
        ProductFile.objects.create(
            product=product,
            file=uploaded,
        )

    legacy_upload = request.FILES.get('model_file')
    if legacy_upload:
        orig_name = os.path.basename(getattr(legacy_upload, 'name', '') or '')
        if orig_name and orig_name not in created_names and product.model_file:
            ProductFile.objects.create(
                product=product,
                file=product.model_file.name,
                original_name=os.path.basename(product.model_file.name),
            )


def _create_pending_product_from_piece(desc, qty, weight, hours, mins, extra, unit_price, total_price, notes):
    """Crea un producto en estado 'pending' a partir de una pieza fuera de catálogo."""
    qty_safe = max(1, int(qty or 1))
    u_price = decimal.Decimal(str(unit_price or 0))
    t_price = decimal.Decimal(str(total_price or 0))
    if u_price <= 0 and t_price > 0:
        u_price = round(t_price / qty_safe, 2)

    return Product.objects.create(
        title=(desc or 'Pieza personalizada')[:200],
        description=(notes or '').strip(),
        price=u_price if u_price > 0 else decimal.Decimal('0.00'),
        weight_grams=weight or 0.0,
        print_time_hours=hours or 0.0,
        print_time_minutes=mins or 0,
        extra_costs=extra or decimal.Decimal('0.00'),
        is_active=False,
        catalog_status='pending',
    )


def product_detail_view(request, slug):
    """Muestra detalles extendidos de una pieza del catálogo."""
    # Admins pueden ver productos ocultos/pendientes (is_active=False)
    base_qs = Product.objects.prefetch_related('categories', 'pack_items__product', 'included_in_packs__pack', 'files')
    if request.user.is_staff:
        product = get_object_or_404(base_qs, slug=slug)
    else:
        product = get_object_or_404(base_qs.exclude(categories__is_private=True).distinct(), slug=slug, is_active=True)

    product_files, legacy_model_file = _get_product_manufacturing_files(product)

    # Packs que contienen esta pieza
    parent_pack_entries = []
    seen_pack_ids = set()
    for pack_entry in product.included_in_packs.all():
        pack = pack_entry.pack
        if not pack or not pack.is_pack or pack.id == product.id:
            continue
        if not pack.is_active and not request.user.is_staff:
            continue
        if not request.user.is_staff and pack.is_in_private_category:
            continue
        if pack.id in seen_pack_ids:
            continue
        seen_pack_ids.add(pack.id)
        parent_pack_entries.append(pack_entry)
        
    related_products = []
    if product.categories.exists():
        related_qs = Product.objects.filter(
            categories__in=product.categories.all(), 
            is_active=True
        ).exclude(id=product.id)
        if not request.user.is_staff:
            related_qs = related_qs.exclude(categories__is_private=True)
        related_products = related_qs.distinct().order_by('?')[:5]
    
    # Sede activa para generar enlace WhatsApp
    branch_slug = request.session.get('branch_slug')
    current_branch = None
    if branch_slug:
        current_branch = Branch.objects.filter(slug=branch_slug, is_active=True).first()
    if not current_branch:
        current_branch = Branch.objects.filter(is_main=True, is_active=True).first()
    
    greeting = current_branch.greeting_name if current_branch else "ProPrint3D"
    whatsapp_num = current_branch.whatsapp if current_branch else "34621042622"

    absolute_url = request.build_absolute_uri()
    wa_message = f"Hola {greeting}, estoy interesado en la pieza: {product.title}\n\n {absolute_url}"
    import urllib.parse
    wa_url = f"https://wa.me/{whatsapp_num}?text={urllib.parse.quote(wa_message)}"
    
    context = {
        'product': product,
        'wa_url': wa_url,
        'related_products': related_products,
        'parent_pack_entries': parent_pack_entries,
        'product_files': product_files,
        'legacy_model_file': legacy_model_file,
        'fidget_badges': _get_product_fidget_badges(product),
    }
    return render(request, 'product_detail.html', context)

def _build_pack_catalog_json(exclude_product_id=None):
    """Serializa los productos simples disponibles para componer packs."""
    qs = Product.objects.filter(is_pack=False).order_by('title')
    if exclude_product_id:
        qs = qs.exclude(id=exclude_product_id)
    items = []
    for p in qs:
        items.append({
            'id': p.id,
            'title': p.title,
            'price': float(p.effective_price or 0),
            'weight_grams': float(p.weight_grams or 0),
            'print_time_hours': float(p.print_time_hours or 0),
            'print_time_minutes': int(p.print_time_minutes or 0),
            'extra_costs': float(p.extra_costs or 0),
            'image_url': p.main_image.url if p.main_image else None,
            'is_active': bool(p.is_active),
        })
    return json.dumps(items)


def _serialize_pack_items(product):
    """Serializa las piezas actuales de un pack para el formulario de edición."""
    if not product or not product.pk:
        return '[]'
    rows = []
    for it in product.pack_items.select_related('product').all():
        rows.append({
            'product_id': it.product_id,
            'title': it.title,
            'quantity': int(it.quantity or 1),
            'weight_grams': float(it.weight_grams or 0),
            'print_time_hours': float(it.print_time_hours or 0),
            'print_time_minutes': int(it.print_time_minutes or 0),
            'extra_costs': float(it.extra_costs or 0),
            'unit_price': float(it.product.effective_price) if (it.product and it.product.effective_price is not None) else None,
            'image_url': it.product.main_image.url if (it.product and it.product.main_image) else None,
        })
    return json.dumps(rows)


def _save_pack_items_for_product(product, raw_pack_items):
    """Guarda o limpia las piezas de un pack y sincroniza sus métricas agregadas si faltan."""
    product.pack_items.all().delete()
    if not product.is_pack:
        return

    try:
        parsed = json.loads(raw_pack_items) if raw_pack_items else []
    except (ValueError, TypeError):
        parsed = []

    if not isinstance(parsed, list):
        parsed = []

    total_weight = 0.0
    total_mins = 0.0
    total_extra = decimal.Decimal('0.00')
    created_items = []

    for idx, item in enumerate(parsed):
        if not isinstance(item, dict):
            continue
        prod_id = item.get('product_id')
        linked_prod = None
        if prod_id:
            try:
                linked_prod = Product.objects.filter(id=int(prod_id), is_pack=False).exclude(id=product.id).first()
            except (ValueError, TypeError):
                linked_prod = None

        title = (item.get('title') or '').strip() or (linked_prod.title if linked_prod else '')
        if not title:
            continue

        try:
            qty = max(1, int(item.get('quantity') or 1))
        except (ValueError, TypeError):
            qty = 1

        try:
            w = float(item.get('weight_grams') if item.get('weight_grams') not in (None, '') else (linked_prod.weight_grams if linked_prod else 0) or 0)
        except (ValueError, TypeError):
            w = 0.0

        try:
            h = float(item.get('print_time_hours') if item.get('print_time_hours') not in (None, '') else (linked_prod.print_time_hours if linked_prod else 0) or 0)
        except (ValueError, TypeError):
            h = 0.0

        try:
            m = int(item.get('print_time_minutes') if item.get('print_time_minutes') not in (None, '') else (linked_prod.print_time_minutes if linked_prod else 0) or 0)
        except (ValueError, TypeError):
            m = 0

        try:
            raw_ext = item.get('extra_costs') if item.get('extra_costs') not in (None, '') else (linked_prod.extra_costs if linked_prod else 0)
            ext = decimal.Decimal(str(raw_ext or 0).replace(',', '.'))
        except Exception:
            ext = decimal.Decimal('0.00')

        created_item = ProductPackItem.objects.create(
            pack=product,
            product=linked_prod,
            title=title[:200],
            quantity=qty,
            weight_grams=w,
            print_time_hours=h,
            print_time_minutes=m,
            extra_costs=ext,
            order=idx,
        )
        created_items.append(created_item)
        total_weight += w * qty
        total_mins += (h * 60 + m) * qty
        total_extra += ext * qty

    update_fields = []
    if created_items and (product.weight_grams is None and product.print_time_hours is None and product.print_time_minutes is None):
        mins_int = int(round(total_mins))
        product.weight_grams = round(total_weight, 2)
        product.print_time_hours = float(mins_int // 60)
        product.print_time_minutes = int(mins_int % 60)
        product.extra_costs = total_extra
        update_fields.extend(['weight_grams', 'print_time_hours', 'print_time_minutes', 'extra_costs'])

    if created_items and not (product.description or '').strip():
        lines = [f"- {it.quantity}x {it.title}" for it in created_items]
        product.description = "Incluye:\n" + "\n".join(lines)
        update_fields.append('description')

    if update_fields:
        product.save(update_fields=update_fields)


# =====================================================================
# VISTA: product_edit_view
# Propósito: Permite al admin editar un producto desde el frontend.
# =====================================================================
@staff_member_required
def product_edit_view(request, slug):
    product = get_object_or_404(Product.objects.prefetch_related('files'), slug=slug)
    was_pending = (product.catalog_status == 'pending')

    if request.method == 'POST':
        post_data = request.POST.copy()
        publish_now = ('publish_to_catalog' in request.POST)
        if publish_now:
            post_data['is_active'] = 'on'

        form = ProductFromCalcForm(post_data, request.FILES, instance=product)
        if form.is_valid():
            product = form.save(commit=False)
            if publish_now or product.is_active:
                product.is_active = True
                product.catalog_status = 'published'
            elif was_pending and post_data.get('catalog_status') != 'hidden':
                product.catalog_status = 'pending'
            else:
                product.catalog_status = 'hidden'

            product.save()
            form.save_m2m()
            _save_pack_items_for_product(product, request.POST.get('pack_items_json', '[]'))
            _save_uploaded_product_files(product, request)
            
            new_category_str = form.cleaned_data.get('new_category', '')
            if new_category_str:
                names = [c.strip() for c in new_category_str.split(',') if c.strip()]
                for name in names:
                    cat, _ = Category.objects.get_or_create(name=name)
                    product.categories.add(cat)
            
            # Manejar nuevas imágenes
            gallery_images = request.FILES.getlist('gallery_images')
            for idx, img in enumerate(gallery_images):
                ProductImage.objects.create(
                    product=product,
                    image=img,
                    is_cover=False
                )
            
            return redirect('product_detail', slug=product.slug)
        pack_items_json = request.POST.get('pack_items_json', '[]')
    else:
        form = ProductFromCalcForm(instance=product)
        pack_items_json = _serialize_pack_items(product)

    product_files, legacy_model_file = _get_product_manufacturing_files(product)
    return render(request, 'product_edit.html', {
        'form': form,
        'product': product,
        'product_files': product_files,
        'legacy_model_file': legacy_model_file,
        'pack_catalog_json': _build_pack_catalog_json(exclude_product_id=product.id),
        'initial_pack_items_json': pack_items_json,
    })

# =====================================================================
# VISTA: admin_dashboard_view
# Propósito: Panel de administración para gestión de costes y scraping.
# NOTA: Protegido con @staff_member_required
# =====================================================================
@staff_member_required
def admin_dashboard_view(request):
    """
    Controlador principal del Dashboard de herramientas internas.
    Maneja tanto la petición GET (mostrar forms vacíos) como
    la POST de la calculadora para procesar costes.
    """
    calc_form = CalculatorForm(request.POST or None)
    scraper_form = ScraperForm(request.POST or None)
    product_form = ProductFromCalcForm()
    
    calculation_result = None
    scraped_data = None
    initial_pack_items_json = '[]'
    
    if request.method == 'POST':
        # Acción 1: Calcular Costes
        if 'calculate_costs' in request.POST and calc_form.is_valid():
            w = calc_form.cleaned_data['weight_grams']
            h = calc_form.cleaned_data['hours']
            m = calc_form.cleaned_data['minutes']
            other = calc_form.cleaned_data['other_materials_cost']
            
            calculation_result = calculate_print_costs(w, h, m, other)
            time_decimal = h + (m/60)
            product_form = ProductFromCalcForm(initial={
                'weight_grams': w,
                'print_time_hours': round(time_decimal, 2),
                'price': calculation_result['suggested_prices']['x2_5'] # default
            })
            
        # Acción 2: Scraping MakerWorld
        elif 'scrape_url' in request.POST and scraper_form.is_valid():
            url = scraper_form.cleaned_data['url']
            scraped_data = scrape_makerworld(url)
            
            if scraped_data.get('success'):
                initial_data = {
                    'title': scraped_data['title'],
                    'description': scraped_data['description'],
                    'makerworld_url': url
                }
                if scraped_data.get('weight_grams'):
                    initial_data['weight_grams'] = scraped_data['weight_grams']
                if scraped_data.get('print_time_hours') is not None:
                    initial_data['print_time_hours'] = scraped_data['print_time_hours']
                if scraped_data.get('print_time_minutes') is not None:
                    initial_data['print_time_minutes'] = scraped_data['print_time_minutes']
                    
                product_form = ProductFromCalcForm(initial=initial_data)
                
        # Acción 3: Guardar nuevo Producto desde el Dashboard
        elif 'save_product' in request.POST:
            product_form_post = ProductFromCalcForm(request.POST, request.FILES)
            initial_pack_items_json = request.POST.get('pack_items_json', '[]')
            if product_form_post.is_valid():
                product = product_form_post.save(commit=False)
                product.save()
                product_form_post.save_m2m()
                _save_pack_items_for_product(product, initial_pack_items_json)
                _save_uploaded_product_files(product, request)
                
                new_category_str = product_form_post.cleaned_data.get('new_category', '')
                if new_category_str:
                    names = [c.strip() for c in new_category_str.split(',') if c.strip()]
                    for name in names:
                        cat, _ = Category.objects.get_or_create(name=name)
                        product.categories.add(cat)
                
                # Manejar múltiples imágenes para ProductImage
                gallery_images = request.FILES.getlist('gallery_images')
                for idx, img in enumerate(gallery_images):
                    ProductImage.objects.create(
                        product=product,
                        image=img,
                        is_cover=(idx == 0 and not product.main_image)
                    )
                    
                return redirect('admin_dashboard')
            else:
                product_form = product_form_post

    context = {
        'calc_form': calc_form,
        'scraper_form': scraper_form,
        'product_form': product_form,
        'calculation_result': calculation_result,
        'scraped_data': scraped_data,
        'pack_catalog_json': _build_pack_catalog_json(),
        'initial_pack_items_json': initial_pack_items_json,
    }
    return render(request, 'admin_dashboard.html', context)

# =====================================================================
# VISTA: quote_builder_view
# Propósito: Interfaz para construir un presupuesto paso a paso.
# =====================================================================
@staff_member_required
def quote_builder_view(request):
    """
    Vista para crear un nuevo presupuesto o añadir items a uno borrador.
    """
    if request.method == 'POST':
        quote_form = QuoteForm(request.POST)
        if quote_form.is_valid():
            quote = quote_form.save(commit=False)
            quote.status = 'Draft'
            quote.save()
            
            # Procesar Items dinámicos
            items_json = request.POST.get('items_json', '[]')
            try:
                items_data = json.loads(items_json)
                for item_data in items_data:
                    # product_id, title, unit_price, quantity
                    title = item_data['title']
                    product = Product.objects.filter(title=title).first()
                    QuoteItem.objects.create(
                        quote=quote,
                        product=product,
                        custom_title=title,
                        quantity=item_data['quantity'],
                        unit_price=item_data['unit_price']
                    )
            except Exception as e:
                pass
                
            quote.update_total() # Recalcular suma
            
            # Redirigir al generador PDF
            return redirect('generate_quote_pdf', quote_id=quote.id)
    else:
        quote_form = QuoteForm()
        
    active_products = list(Product.objects.filter(Q(is_active=True) | Q(catalog_status='pending')).order_by('title'))
    context = {
        'quote_form': quote_form,
        'products': active_products,
        'products_json': json.dumps([{
            'id': p.id,
            'title': p.title,
            'price': float(p.effective_price or p.price or 0),
            'image_url': p.main_image.url if p.main_image else None,
            'is_pending': (p.catalog_status == 'pending'),
        } for p in active_products], default=str),
    }
    return render(request, 'quote_builder.html', context)



# =====================================================================
# VISTA: generate_quote_pdf_view
# Propósito: Exportar un presupuesto a WeasyPrint.
# =====================================================================
from django.template.loader import render_to_string
from weasyprint import HTML
import unicodedata
import re
import datetime

def get_quote_pdf_filename(client_name, date_val=None):
    """
    Genera el nombre de archivo con formato: Presupuesto_Nombre_AÑOMESDIA.pdf
    Ejemplo: Presupuesto_Juan_20261030.pdf
    """
    if not date_val:
        date_str = datetime.date.today().strftime('%Y%m%d')
    elif isinstance(date_val, (datetime.date, datetime.datetime)):
        date_str = date_val.strftime('%Y%m%d')
    else:
        try:
            date_str = datetime.date.fromisoformat(str(date_val)).strftime('%Y%m%d')
        except Exception:
            date_str = datetime.date.today().strftime('%Y%m%d')

    # Normalizar acentos a ASCII y sanitizar caracteres no válidos en filenames
    normalized = unicodedata.normalize('NFKD', str(client_name or '')).encode('ASCII', 'ignore').decode('utf-8')
    clean_name = re.sub(r'[^\w\-]', '_', normalized).strip('_')
    clean_name = re.sub(r'_+', '_', clean_name)
    if not clean_name:
        clean_name = 'Cliente'

    return f"Presupuesto_{clean_name}_{date_str}.pdf"

def get_quote_logo_base64():
    """Obtiene el logo de ProPrint3D optimizado en base64 para incluir en los presupuestos PDF."""
    try:
        from django.conf import settings
        from PIL import Image
        import base64
        import io
        static_dir = os.path.join(settings.BASE_DIR, 'static', 'images')
        for fname in ['proprint3d_logo_transparent.png', 'logo_square.png', 'favicon-192x192.png']:
            img_path = os.path.join(static_dir, fname)
            if os.path.exists(img_path):
                with Image.open(img_path) as img:
                    img.thumbnail((260, 120), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    img.save(buf, format='PNG', optimize=True)
                    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode('utf-8')
    except Exception:
        pass
    return None

def generate_quote_pdf_view(request, quote_id):
    """
    Busca el presupuesto, genera un PDF en memoria usando una plantilla HTML
    y lo devuelve como archivo descargable con el nombre: Presupuesto_Nombre_AÑOMESDIA.pdf
    """
    quote = get_object_or_404(Quote, id=quote_id)
    quote_branch = quote.branch
    if not quote_branch:
        req_branch = request.GET.get('branch') or request.session.get('crm_branch_slug') or request.session.get('branch_slug')
        if req_branch and req_branch != 'all':
            quote_branch = Branch.objects.filter(slug=req_branch, is_active=True).first()
    if not quote_branch:
        quote_branch = Branch.objects.filter(is_main=True, is_active=True).first() or Branch.objects.first()
    
    # Generar el HTML
    context = {
        'quote': quote,
        'quote_branch': quote_branch,
        'logo_b64': get_quote_logo_base64(),
        'request': request,
    }
    html_string = render_to_string('quote_pdf.html', context)
    
    # Crear PDF con WeasyPrint
    pdf_file = HTML(string=html_string, base_url=request.build_absolute_uri('/')).write_pdf()
    
    filename = get_quote_pdf_filename(quote.client_name, quote.created_at)
    response = HttpResponse(pdf_file, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    
    return response

@staff_member_required
def generate_order_quote_pdf_view(request, order_id):
    """
    Genera el PDF del presupuesto directamente desde los detalles de un Pedido (Order) del CRM.
    Nombre de archivo: Presupuesto_Nombre_AÑOMESDIA.pdf (ej: Presupuesto_Juan_20261030.pdf)
    """
    order = get_object_or_404(Order.objects.prefetch_related('items', 'items__product'), id=order_id)
    
    items = []
    order_items = list(order.items.all())
    sum_items_price = 0.0
    if order_items:
        for item in order_items:
            unit_price_val = float(item.unit_price or 0.00)
            qty_val = int(item.quantity or 1)
            line_price_val = float(item.price or (unit_price_val * qty_val))
            sum_items_price += line_price_val
            items.append({
                'custom_title': item.description or (item.product.title if item.product else 'Pieza a medida'),
                'product': item.product,
                'quantity': qty_val,
                'unit_price': f"{unit_price_val:.2f}",
                'calculated_cost': f"{line_price_val:.2f}",
                'dimensions': item.product.dimensions if (item.product and item.product.dimensions) else None
            })
    else:
        unit_price_val = float(order.unit_price or order.price or 0.00)
        qty_val = int(order.quantity or 1)
        line_price_val = float(order.price or (unit_price_val * qty_val))
        sum_items_price += line_price_val
        items.append({
            'custom_title': order.description or (order.product.title if order.product else 'Pieza a medida'),
            'product': order.product,
            'quantity': qty_val,
            'unit_price': f"{unit_price_val:.2f}",
            'calculated_cost': f"{line_price_val:.2f}",
            'dimensions': order.product.dimensions if (order.product and order.product.dimensions) else None
        })

    shipping_cost_val = float(order.shipping_cost or 0.00)
    has_shipping = bool(order.include_shipping_in_total and shipping_cost_val > 0)
    shipping_title = "Envío certificado"
    if has_shipping or order.include_shipping_in_total:
        service_lower = str(order.correos_service or '').lower()
        shipping_lower = str(order.shipping or '').lower()
        if any(k in service_lower for k in ['ordinari', 'sin seguimiento', 'sin_seguimiento', 'no certificad', 'no_certificad']) or 'ordinari' in shipping_lower:
            shipping_title = "Envío ordinario (sin seguimiento)"
        elif 'certificad' in service_lower or 'certificad' in shipping_lower or order.shipping == 'Correos':
            shipping_title = "Envío certificado"
        elif order.shipping and order.shipping not in ['Otro', '']:
            shipping_title = f"Envío ({order.shipping})"
        else:
            shipping_title = "Envío"
    else:
        shipping_title = None

    include_tax = order.has_vat
    if sum_items_price <= 0 and order.price:
        base_order_p = float(order.price)
        if order.include_shipping_in_total and has_shipping:
            base_order_p = max(0.00, base_order_p - shipping_cost_val)
        if include_tax:
            subtotal_val = round(base_order_p / 1.21, 2)
        else:
            subtotal_val = round(base_order_p, 2)
    else:
        subtotal_val = round(sum_items_price, 2)

    if include_tax:
        tax_amount_val = round(subtotal_val * 0.21, 2)
        tax_name = "IVA incl."
        tax_percentage = 21.00
        calculated_total_val = round(subtotal_val + tax_amount_val + (shipping_cost_val if has_shipping else 0.00), 2)
    else:
        tax_amount_val = 0.00
        tax_name = "Sin IVA"
        tax_percentage = 0.00
        calculated_total_val = round(subtotal_val + (shipping_cost_val if has_shipping else 0.00), 2)

    discount_amount_val = 0.00
    discount_percent_val = 0
    if order.price is not None and (calculated_total_val - float(order.price)) > 0.01:
        total_val = round(float(order.price), 2)
        discount_amount_val = round(calculated_total_val - total_val, 2)
        if calculated_total_val > 0:
            discount_percent_val = int(round((discount_amount_val / calculated_total_val) * 100))
    else:
        total_val = calculated_total_val

    tracking_num = (order.tracking_number or '').strip()
    tracking_url = order.correos_tracking_url if tracking_num else None

    # Determinar sede emisora del presupuesto para el pedido
    quote_branch = order.branch
    if not quote_branch and order.customer and order.customer.branch:
        quote_branch = order.customer.branch
    if not quote_branch:
        requested_branch_slug = request.GET.get('branch') or request.session.get('crm_branch_slug') or request.session.get('branch_slug')
        if requested_branch_slug and requested_branch_slug != 'all':
            quote_branch = Branch.objects.filter(slug=requested_branch_slug, is_active=True).first()
    if not quote_branch:
        cp = (order.shipping_postal_code or '').strip()
        prov = (order.shipping_province or '').strip().lower()
        if cp.startswith('35') or cp.startswith('38') or 'palmas' in prov or 'tenerife' in prov or 'canarias' in prov:
            quote_branch = Branch.objects.filter(slug='canarias', is_active=True).first()
    if not quote_branch:
        quote_branch = Branch.objects.filter(is_main=True, is_active=True).first() or Branch.objects.first()

    quote_data = {
        'id': order.id,
        'client_name': order.client_name,
        'client_contact': order.client_contact or 'No especificado',
        'created_at': order.order_date or datetime.date.today(),
        'notes': order.notes,
        'items': items,
        'subtotal': f"{subtotal_val:.2f}",
        'shipping_cost': f"{shipping_cost_val:.2f}" if has_shipping else None,
        'shipping_title': shipping_title,
        'tracking_number': tracking_num if (has_shipping or order.include_shipping_in_total) else None,
        'tracking_url': tracking_url if (has_shipping or order.include_shipping_in_total) else None,
        'include_shipping_in_total': bool(order.include_shipping_in_total),
        'include_tax': include_tax,
        'tax_name': tax_name,
        'tax_percentage': tax_percentage,
        'tax_amount': f"{tax_amount_val:.2f}",
        'discount_amount': f"{discount_amount_val:.2f}" if discount_amount_val > 0 else None,
        'discount_percent': discount_percent_val,
        'total_price': f"{total_val:.2f}",
        'branch': quote_branch,
    }

    # Si el pedido en base de datos no tenía branch fijado, sincronizarlo
    if not order.branch and quote_branch:
        order.branch = quote_branch
        order.save(update_fields=['branch'])

    context = {
        'quote': quote_data,
        'order': order,
        'quote_branch': quote_branch,
        'logo_b64': get_quote_logo_base64(),
        'request': request,
    }
    
    html_string = render_to_string('quote_pdf.html', context)
    pdf_file = HTML(string=html_string, base_url=request.build_absolute_uri('/')).write_pdf()
    
    filename = get_quote_pdf_filename(order.client_name, order.order_date or datetime.date.today())
    response = HttpResponse(pdf_file, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response

# =====================================================================
# VISTA: whatsapp_catalog_feed_view
# Propósito: Exportar / Sincronizar catálogo para WhatsApp Business y Meta
# =====================================================================
def whatsapp_catalog_feed_view(request):
    """
    Genera el Data Feed oficial en formato CSV compatible con Meta Commerce Manager,
    WhatsApp Business Catalog, Facebook Shop e Instagram Shopping.
    Soporta descarga directa con ?download=1 o sincronización desatendida por URL.
    """
    category_slug = request.GET.get('category', '').strip()
    
    # Solo piezas activas en el catálogo público (excluyendo categorías privadas)
    products_qs = (
        Product.objects.filter(is_active=True)
        .exclude(categories__is_private=True)
        .distinct()
        .prefetch_related('categories')
        .order_by('-created_at')
    )
    if category_slug:
        if category_slug == 'ofertas':
            products_qs = products_qs.filter(is_on_sale=True)
        else:
            products_qs = products_qs.filter(categories__slug=category_slug).distinct()
            
    is_download = request.GET.get('download') == '1'
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    disposition = 'attachment' if is_download else 'inline'
    filename = f"catalogo_proprint3d_{category_slug or 'completo'}.csv"
    response['Content-Disposition'] = f'{disposition}; filename="{filename}"'
    
    # Escribir BOM UTF-8 para compatibilidad perfecta con Excel y Meta
    response.write('\ufeff')
    
    writer = csv.writer(response)
    # Cabecera estándar de catálogo de Meta
    writer.writerow([
        'id',
        'title',
        'description',
        'availability',
        'condition',
        'price',
        'sale_price',
        'link',
        'image_link',
        'brand',
        'google_product_category',
        'product_type',
    ])
    
    base_url = request.build_absolute_uri('/')[:-1]
    default_image_url = f"{base_url}/static/images/hero_3d_render.png"
    
    for product in products_qs:
        item_id = f"PROPRINT-{product.id}"
        title = product.title.replace('\n', ' ').replace('\r', ' ').strip()[:150]
        desc = strip_tags(product.description or product.title).replace('\n', ' ').replace('\r', ' ').strip()
        if not desc:
            desc = title
        desc = desc[:5000]
        
        availability = 'in stock'
        condition = 'new'
        price = f"{float(product.price):.2f} EUR"
        sale_price = f"{float(product.sale_price):.2f} EUR" if (product.is_on_sale and product.sale_price) else ""
        
        product_link = request.build_absolute_uri(reverse('product_detail', args=[product.slug]))
        if product.main_image:
            image_link = request.build_absolute_uri(product.main_image.url)
        else:
            image_link = default_image_url
            
        # Asegurar protocolo HTTPS para cumplir los requisitos de Meta
        if not product_link.startswith('https://') and 'localhost' not in product_link and '127.0.0.1' not in product_link:
            product_link = 'https://' + product_link.split('://', 1)[-1]
        if not image_link.startswith('https://') and 'localhost' not in image_link and '127.0.0.1' not in image_link:
            image_link = 'https://' + image_link.split('://', 1)[-1]
            
        brand = "ProPrint3D"
        first_cat = product.categories.first()
        product_type = first_cat.name if first_cat else "Impresión 3D"
        
        writer.writerow([
            item_id,
            title,
            desc,
            availability,
            condition,
            price,
            sale_price,
            product_link,
            image_link,
            brand,
            'Arts & Entertainment > Hobbies & Creative Arts > Crafts & Hobbies > 3D Printing',
            product_type,
        ])
        
    return response


# =====================================================================
# VISTA: generate_category_catalog_pdf_view
# Propósito: Exportar catálogo PDF de una categoría o general.
# =====================================================================
def _parse_catalog_pdf_options(request, category_slug=None):
    """Extrae y normaliza las opciones de configuración del catálogo PDF desde la petición."""
    categories_param = request.GET.getlist('categories') or request.POST.getlist('categories')
    if not categories_param:
        cat_str = category_slug or request.GET.get('category', '').strip() or request.POST.get('category', '').strip()
        if cat_str:
            categories_param = [c.strip() for c in cat_str.split(',') if c.strip()]

    raw_prices = request.GET.get('include_prices', request.POST.get('include_prices', '1'))
    include_prices = str(raw_prices).lower() in ('1', 'true', 'on', 'yes')

    raw_desc = request.GET.get('include_descriptions', request.POST.get('include_descriptions', '0'))
    include_descriptions = str(raw_desc).lower() in ('1', 'true', 'on', 'yes')

    raw_force = request.GET.get('force', request.POST.get('force', '0'))
    force = str(raw_force).lower() in ('1', 'true', 'on', 'yes')

    custom_title = request.GET.get('custom_title', request.POST.get('custom_title', '')).strip()
    custom_subtitle = request.GET.get('custom_subtitle', request.POST.get('custom_subtitle', '')).strip()
    custom_slogan = request.GET.get('custom_slogan', request.POST.get('custom_slogan', '')).strip()
    custom_description = request.GET.get('custom_description', request.POST.get('custom_description', '')).strip()

    catalog_branch = None
    branch_param = (request.GET.get('branch') or request.POST.get('branch') or '').strip().lower()
    if branch_param and branch_param != 'all':
        catalog_branch = Branch.objects.filter(slug=branch_param, is_active=True).first()

    try:
        if not catalog_branch and hasattr(request.user, 'profile') and request.user.profile and request.user.profile.branch:
            catalog_branch = request.user.profile.branch
    except Exception:
        pass

    try:
        if not catalog_branch and request.session.get('branch_slug'):
            catalog_branch = Branch.objects.filter(slug=request.session.get('branch_slug'), is_active=True).first()
    except Exception:
        pass

    if not catalog_branch:
        catalog_branch = Branch.objects.filter(is_main=True, is_active=True).first()

    return {
        'category_slugs': categories_param,
        'include_prices': include_prices,
        'include_descriptions': include_descriptions,
        'custom_title': custom_title,
        'custom_subtitle': custom_subtitle,
        'custom_slogan': custom_slogan,
        'custom_description': custom_description,
        'branch': catalog_branch,
        'force': force,
    }


def _build_catalog_pdf_download_url(cache_key, preview=False):
    base_url = reverse('generate_catalog_pdf')
    preview_flag = '1' if preview else '0'
    return f"{base_url}?cache_key={cache_key}&preview={preview_flag}"


@staff_member_required
def prepare_catalog_pdf_api(request):
    """
    Prepara un catálogo PDF: si ya existe en la caché en disco responde de inmediato;
    si no, inicia un subproceso aislado en segundo plano para evitar timeouts y picos de RAM.
    """
    try:
        from .utils.catalog_pdf import start_catalog_pdf_background_job

        opts = _parse_catalog_pdf_options(request)
        preview = str(request.GET.get('preview', request.POST.get('preview', '0'))).lower() in ('1', 'true', 'on', 'yes')

        result = start_catalog_pdf_background_job(
            category_slugs=opts['category_slugs'],
            include_prices=opts['include_prices'],
            include_descriptions=opts['include_descriptions'],
            custom_title=opts['custom_title'],
            custom_subtitle=opts['custom_subtitle'],
            custom_slogan=opts['custom_slogan'],
            custom_description=opts['custom_description'],
            branch=opts['branch'],
            force=opts['force'],
        )
        cache_key = result['cache_key']
        payload = {
            'status': result['status'],
            'cached': result.get('cached', False),
            'cache_key': cache_key,
        }
        if result['status'] == 'ready':
            payload['filename'] = result.get('filename')
            payload['size_bytes'] = result.get('size_bytes')
            payload['download_url'] = _build_catalog_pdf_download_url(cache_key, preview=preview)
        return JsonResponse(payload)
    except Exception as e:
        return JsonResponse({'status': 'error', 'error': str(e)}, status=500)


@staff_member_required
def catalog_pdf_status_api(request):
    """Consulta el estado de un trabajo de generación de catálogo PDF."""
    from .utils.catalog_pdf import get_catalog_pdf_job_status

    cache_key = request.GET.get('key', '').strip()
    preview = str(request.GET.get('preview', '0')).lower() in ('1', 'true', 'on', 'yes')
    status_data = get_catalog_pdf_job_status(cache_key)

    if status_data.get('status') == 'ready':
        status_data['download_url'] = _build_catalog_pdf_download_url(cache_key, preview=preview)
    elif status_data.get('status') == 'invalid':
        return JsonResponse(status_data, status=400)

    return JsonResponse(status_data)


@staff_member_required
def generate_category_catalog_pdf_view(request, category_slug=None):
    """
    Genera y descarga el catálogo oficial en formato PDF con caché persistente en disco.
    Solo accesible por administradores.
    """
    import logging
    import traceback
    view_logger = logging.getLogger(__name__)

    try:
        from .utils.catalog_pdf import generate_catalog_pdf_to_cache, get_cached_catalog_pdf

        preview = request.GET.get('preview', request.POST.get('preview', '0'))
        disposition = 'inline' if str(preview).lower() in ('1', 'true', 'on', 'yes') else 'attachment'

        cache_key = request.GET.get('cache_key', '').strip()
        if cache_key:
            cached = get_cached_catalog_pdf(cache_key)
            if cached:
                response = FileResponse(open(cached['pdf_path'], 'rb'), content_type='application/pdf')
                response['Content-Disposition'] = f'{disposition}; filename="{cached["filename"]}"'
                return response

        opts = _parse_catalog_pdf_options(request, category_slug=category_slug)
        result = generate_catalog_pdf_to_cache(
            category_slugs=opts['category_slugs'],
            include_prices=opts['include_prices'],
            include_descriptions=opts['include_descriptions'],
            custom_title=opts['custom_title'],
            custom_subtitle=opts['custom_subtitle'],
            custom_slogan=opts['custom_slogan'],
            custom_description=opts['custom_description'],
            branch=opts['branch'],
            force=opts['force'],
        )

        response = FileResponse(open(result['pdf_path'], 'rb'), content_type='application/pdf')
        response['Content-Disposition'] = f'{disposition}; filename="{result["filename"]}"'
        return response

    except Exception as e:
        tb = traceback.format_exc()
        view_logger.error(f"Error generando catálogo PDF: {e}\n{tb}")
        if request.user.is_staff:
            error_html = (
                f"<div style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;max-width:850px;margin:40px auto;padding:24px;background:#fef2f2;border:1px solid #f87171;border-radius:16px;color:#991b1b;box-shadow:0 10px 25px -5px rgba(0,0,0,0.1);'>"
                f"<h2 style='margin-top:0;display:flex;align-items:center;gap:8px;'>⚠️ Error al generar el Catálogo PDF</h2>"
                f"<p style='font-size:15px;margin-bottom:12px;'><strong>Detalle:</strong> {e}</p>"
                f"<details style='margin-top:16px;' open><summary style='cursor:pointer;font-weight:bold;margin-bottom:8px;'>Ver traza técnica del servidor:</summary>"
                f"<pre style='background:#ffffff;padding:16px;border-radius:10px;border:1px solid #fca5a5;overflow-x:auto;font-size:12px;color:#7f1d1d;line-height:1.5;'>{tb}</pre>"
                f"</details>"
                f"<div style='margin-top:20px;'><a href='/crm/' style='display:inline-block;padding:10px 18px;background:#dc2626;color:#ffffff;text-decoration:none;font-weight:bold;border-radius:8px;'>Volver al CRM</a></div>"
                f"</div>"
            )
            return HttpResponse(error_html, status=500)
        return HttpResponse("Error interno al procesar el catálogo PDF.", status=500)


def _serialize_published_catalog(request, item):
    """Serializa un PublishedCatalog con su URL pública lista para compartir."""
    public_path = reverse('public_published_catalog_pdf', kwargs={'slug': item.slug})
    public_url = request.build_absolute_uri(public_path)
    if not public_url.startswith('https://') and 'localhost' not in public_url and '127.0.0.1' not in public_url:
        public_url = 'https://' + public_url.split('://', 1)[-1]

    file_exists = bool(item.pdf_file and item.pdf_file.name and os.path.exists(item.pdf_file.path))
    size_bytes = item.file_size_bytes or (os.path.getsize(item.pdf_file.path) if file_exists else 0)

    return {
        'id': item.id,
        'title': item.title,
        'slug': item.slug,
        'public_url': public_url,
        'preview_url': f"{public_path}?preview=1",
        'download_url': public_path,
        'category_slugs': item.category_list,
        'include_prices': item.include_prices,
        'include_descriptions': item.include_descriptions,
        'custom_title': item.custom_title,
        'custom_subtitle': item.custom_subtitle,
        'custom_slogan': item.custom_slogan,
        'custom_description': item.custom_description,
        'branch_slug': item.branch_slug,
        'total_products': item.total_products,
        'file_size_bytes': size_bytes,
        'download_count': item.download_count,
        'file_exists': file_exists,
        'updated_at': item.updated_at.strftime('%d/%m/%Y %H:%M'),
    }


def public_published_catalog_pdf_view(request, slug):
    """
    Endpoint público (sin login) para descargar un catálogo PDF guardado/publicado.
    Por defecto fuerza descarga directa (attachment) para que al abrir desde un Estado
    de WhatsApp el cliente lo reciba en su dispositivo y pueda compartirlo fácilmente.
    Con ?preview=1 lo abre inline en navegador (usado desde el panel admin).
    """
    from django.http import Http404
    from .utils.catalog_pdf import sanitize_filename

    catalog = get_object_or_404(PublishedCatalog, slug=slug)
    if catalog.category_list and not request.user.is_staff:
        if Category.objects.filter(slug__in=catalog.category_list, is_private=True).exists():
            raise Http404("Este catálogo no está disponible.")
    if not catalog.pdf_file or not catalog.pdf_file.name or not os.path.exists(catalog.pdf_file.path):
        raise Http404("El archivo PDF de este catálogo aún no está disponible.")

    preview = str(request.GET.get('preview', '0')).lower() in ('1', 'true', 'on', 'yes')
    disposition = 'inline' if preview else 'attachment'
    safe_name = sanitize_filename(catalog.title or catalog.slug)
    download_filename = f"Catalogo_ProPrint3D_{safe_name}.pdf"

    if request.method == 'GET' and not preview:
        PublishedCatalog.objects.filter(pk=catalog.pk).update(download_count=F('download_count') + 1)

    response = FileResponse(open(catalog.pdf_file.path, 'rb'), content_type='application/pdf')
    response['Content-Disposition'] = f'{disposition}; filename="{download_filename}"'
    response['X-Robots-Tag'] = 'noindex'
    return response


@staff_member_required
def list_published_catalogs_api(request):
    """Devuelve la lista de catálogos PDF publicados para gestionarlos y compartirlos."""
    items = PublishedCatalog.objects.all()
    return JsonResponse({
        'catalogs': [_serialize_published_catalog(request, item) for item in items]
    })


@staff_member_required
@require_POST
def publish_catalog_pdf_api(request):
    """
    Publica o actualiza un catálogo PDF guardado a partir de una clave ya generada en caché,
    dejando un enlace público estable en /catalogo-pdf/<slug>/.
    """
    from django.core.files import File
    from django.utils.text import slugify
    from .utils.catalog_pdf import get_cached_catalog_pdf, sanitize_filename

    try:
        data = json.loads(request.body.decode('utf-8')) if request.content_type == 'application/json' else request.POST
    except Exception:
        data = request.POST

    cache_key = str(data.get('cache_key', '')).strip()
    cached = get_cached_catalog_pdf(cache_key)
    if not cached:
        return JsonResponse({'error': 'El PDF todavía no está listo en caché. Inténtalo de nuevo.'}, status=400)

    publish_id = data.get('publish_id')
    if publish_id:
        published = get_object_or_404(PublishedCatalog, pk=publish_id)
    else:
        raw_title = str(data.get('title') or data.get('custom_title') or '').strip()
        if not raw_title:
            cats = data.get('category_slugs') or []
            if isinstance(cats, str):
                cats = [c.strip() for c in cats.split(',') if c.strip()]
            raw_title = ' & '.join(c.capitalize() for c in cats) if cats else 'Catálogo General'

        raw_slug = str(data.get('slug') or '').strip()
        base_slug = slugify(raw_slug or raw_title) or 'catalogo'
        slug = base_slug
        counter = 2
        while PublishedCatalog.objects.filter(slug=slug).exists():
            slug = f"{base_slug}-{counter}"
            counter += 1

        raw_cats = data.get('category_slugs') or ''
        if isinstance(raw_cats, list):
            cats_list = [str(c).strip() for c in raw_cats if str(c).strip()]
            cats_str = ','.join(cats_list)
        else:
            cats_str = str(raw_cats).strip()
            cats_list = [c.strip() for c in cats_str.split(',') if c.strip()]

        if cats_list and Category.objects.filter(slug__in=cats_list, is_private=True).exists():
            return JsonResponse(
                {'error': 'No se puede publicar un enlace público para una categoría privada.'},
                status=400,
            )

        published = PublishedCatalog(
            title=raw_title[:150],
            slug=slug[:160],
            category_slugs=cats_str,
            include_prices=str(data.get('include_prices', '1')).lower() in ('1', 'true', 'on', 'yes'),
            include_descriptions=str(data.get('include_descriptions', '0')).lower() in ('1', 'true', 'on', 'yes'),
            custom_title=str(data.get('custom_title') or '').strip()[:200],
            custom_subtitle=str(data.get('custom_subtitle') or '').strip()[:200],
            custom_slogan=str(data.get('custom_slogan') or '').strip()[:250],
            custom_description=str(data.get('custom_description') or '').strip(),
            branch_slug=str(data.get('branch_slug') or '').strip()[:50],
        )

    # Reemplazar archivo anterior en disco si existe
    if published.pk and published.pdf_file and published.pdf_file.name:
        try:
            old_path = published.pdf_file.path
            if os.path.exists(old_path):
                os.remove(old_path)
        except Exception:
            pass

    target_filename = f"{sanitize_filename(published.slug)}.pdf"
    with open(cached['pdf_path'], 'rb') as f:
        published.pdf_file.save(target_filename, File(f), save=False)

    published.total_products = int(cached.get('total_products') or 0)
    published.file_size_bytes = int(cached.get('size_bytes') or 0)
    published.save()

    return JsonResponse({
        'success': True,
        'catalog': _serialize_published_catalog(request, published),
    })


@staff_member_required
@require_POST
def refresh_published_catalog_prepare_api(request, catalog_id):
    """Lanza la regeneración en segundo plano de un catálogo ya publicado usando su configuración."""
    from .utils.catalog_pdf import start_catalog_pdf_background_job

    published = get_object_or_404(PublishedCatalog, pk=catalog_id)
    branch = None
    if published.branch_slug:
        branch = Branch.objects.filter(slug=published.branch_slug, is_active=True).first()
    if not branch:
        branch = Branch.objects.filter(is_main=True, is_active=True).first()

    result = start_catalog_pdf_background_job(
        category_slugs=published.category_list,
        include_prices=published.include_prices,
        include_descriptions=published.include_descriptions,
        custom_title=published.custom_title,
        custom_subtitle=published.custom_subtitle,
        custom_slogan=published.custom_slogan,
        custom_description=published.custom_description,
        branch=branch,
        force=True,
    )
    return JsonResponse({
        'status': result['status'],
        'cache_key': result['cache_key'],
        'publish_id': published.id,
    })


@staff_member_required
@require_POST
def delete_published_catalog_api(request, catalog_id):
    """Elimina un catálogo publicado y su PDF almacenado en disco."""
    published = get_object_or_404(PublishedCatalog, pk=catalog_id)
    if published.pdf_file and published.pdf_file.name:
        try:
            if os.path.exists(published.pdf_file.path):
                os.remove(published.pdf_file.path)
        except Exception:
            pass
    published.delete()
    return JsonResponse({'success': True})

# =====================================================================
# VISTA: crm_dashboard_view
# Propósito: Panel de control de pedidos para administradores.
# =====================================================================
from django.db.models import Sum, F, Count

import calendar
import datetime
from django.http import JsonResponse
import json


def _resolve_crm_branch(request, explicit_slug=None, explicit_id=None, allow_all=False):
    """Resuelve la sede activa en el CRM respetando el aislamiento de usuarios de sucursal."""
    user_branch = None
    if hasattr(request.user, 'profile') and request.user.profile.branch:
        user_branch = request.user.profile.branch

    if not request.user.is_superuser:
        return user_branch or Branch.objects.filter(is_main=True, is_active=True).first()

    if explicit_id:
        b = Branch.objects.filter(id=explicit_id, is_active=True).first()
        if b:
            return b

    slug = (
        explicit_slug
        or request.GET.get('branch')
        or request.session.get('crm_branch_slug')
        or request.session.get('branch_slug', 'espana')
    )
    slug = str(slug).strip().lower()
    if allow_all and slug == 'all':
        return None

    branch = Branch.objects.filter(slug=slug, is_active=True).first()
    if not branch:
        branch = Branch.objects.filter(is_main=True, is_active=True).first() or Branch.objects.first()
    return branch


def _filter_customers_by_branch(queryset, branch):
    """Filtra clientes por sede; los registros legacy sin sede solo se ven en la sede principal."""
    if branch is None:
        return queryset
    if branch.is_main:
        return queryset.filter(Q(branch=branch) | Q(branch__isnull=True))
    return queryset.filter(branch=branch)


def _customer_matches_branch(customer, branch):
    """Comprueba si un cliente pertenece a la sede dada."""
    if not customer or not branch:
        return bool(customer)
    if customer.branch_id == branch.id:
        return True
    return customer.branch_id is None and branch.is_main

@staff_member_required
def crm_dashboard_view(request):
    """
    Muestra la lista de pedidos con filtro de período desde-hasta y buscador.
    """
    search_query = request.GET.get('q', '').strip()
    
    # Filtros de rango y modo solo activos (no cobrados de todas las fechas)
    reset_filters = request.GET.get('reset_filters', '').strip().lower() in ('1', 'true', 'yes')
    raw_active_only = request.GET.get('active_only', '').strip().lower()
    explicit_active_only = raw_active_only in ('1', 'true', 'on', 'yes')
    explicit_date_apply = request.GET.get('date_apply', '').strip().lower() in ('1', 'true', 'yes')

    raw_year_from = request.GET.get('year_from', '').strip()
    raw_month_from = request.GET.get('month_from', '').strip()
    raw_year_to = request.GET.get('year_to', '').strip()
    raw_month_to = request.GET.get('month_to', '').strip()
    if not raw_year_from and request.GET.get('year'):
        raw_year_from = request.GET.get('year').strip()
    if not raw_month_from and request.GET.get('month'):
        raw_month_from = request.GET.get('month').strip()

    has_url_dates = any([raw_year_from, raw_month_from, raw_year_to, raw_month_to])

    if reset_filters:
        active_only = False
        year_from = month_from = year_to = month_to = ''
        request.session['crm_filter_mode'] = 'all'
        request.session.pop('crm_filter_dates', None)
    elif explicit_active_only:
        active_only = True
        year_from = month_from = year_to = month_to = ''
        request.session['crm_filter_mode'] = 'active_only'
        request.session.pop('crm_filter_dates', None)
    elif explicit_date_apply or has_url_dates:
        active_only = False
        year_from = raw_year_from
        month_from = raw_month_from
        year_to = raw_year_to
        month_to = raw_month_to
        if explicit_date_apply or request.session.get('crm_filter_mode') != 'active_only':
            if has_url_dates:
                request.session['crm_filter_mode'] = 'dates'
                request.session['crm_filter_dates'] = {
                    'year_from': year_from,
                    'month_from': month_from,
                    'year_to': year_to,
                    'month_to': month_to,
                }
            else:
                request.session['crm_filter_mode'] = 'all'
                request.session.pop('crm_filter_dates', None)
    else:
        saved_mode = request.session.get('crm_filter_mode', '')
        if saved_mode == 'active_only':
            active_only = True
            year_from = month_from = year_to = month_to = ''
        elif saved_mode == 'dates':
            active_only = False
            saved_dates = request.session.get('crm_filter_dates') or {}
            year_from = str(saved_dates.get('year_from', '') or '').strip()
            month_from = str(saved_dates.get('month_from', '') or '').strip()
            year_to = str(saved_dates.get('year_to', '') or '').strip()
            month_to = str(saved_dates.get('month_to', '') or '').strip()
        else:
            active_only = False
            year_from = month_from = year_to = month_to = ''
        
    # -------------------------------------------------------------
    # CONTROL DE SEDE (MULTI-SUCURSAL)
    # -------------------------------------------------------------
    user_branch = None
    if hasattr(request.user, 'profile') and request.user.profile.branch:
        user_branch = request.user.profile.branch

    crm_branches = cache.get_or_set(
        'proprint3d:all_branches',
        lambda: list(Branch.objects.filter(is_active=True).order_by('-is_main', 'name')),
        300,
    )
    is_superuser = request.user.is_superuser

    if is_superuser:
        selected_branch_slug = request.GET.get('branch')
        if not selected_branch_slug:
            selected_branch_slug = request.session.get('crm_branch_slug') or request.session.get('branch_slug', 'espana')
        selected_branch_slug = selected_branch_slug.strip().lower()
        if selected_branch_slug == 'all':
            selected_branch = None
            request.session['crm_branch_slug'] = 'all'
        else:
            selected_branch = Branch.objects.filter(slug=selected_branch_slug, is_active=True).first()
            if not selected_branch:
                selected_branch = Branch.objects.filter(is_main=True, is_active=True).first()
                selected_branch_slug = selected_branch.slug if selected_branch else 'espana'
            request.session['crm_branch_slug'] = selected_branch_slug
            request.session['branch_slug'] = selected_branch_slug
    else:
        # Administrador de sucursal (restringido a su propia sede)
        selected_branch = user_branch or Branch.objects.filter(is_main=True, is_active=True).first()
        selected_branch_slug = selected_branch.slug if selected_branch else 'espana'
        request.session['crm_branch_slug'] = selected_branch_slug
        request.session['branch_slug'] = selected_branch_slug

    orders = Order.objects.all().order_by('-order_date')

    # Filtrar por sede si no es la vista consolidada 'all'
    if selected_branch:
        if selected_branch.is_main:
            orders = orders.filter(Q(branch=selected_branch) | Q(branch__isnull=True))
        else:
            orders = orders.filter(branch=selected_branch)
    
    date_from = None
    date_to = None
    
    if year_from:
        try:
            y_f = int(year_from)
            m_f = int(month_from) if month_from else 1
            date_from = datetime.date(y_f, m_f, 1)
        except ValueError:
            pass
            
    if year_to:
        try:
            y_t = int(year_to)
            m_t = int(month_to) if month_to else 12
            last_day = calendar.monthrange(y_t, m_t)[1]
            date_to = datetime.date(y_t, m_t, last_day)
        except ValueError:
            pass
    elif year_from and month_to:
        try:
            y_t = int(year_from)
            m_t = int(month_to)
            last_day = calendar.monthrange(y_t, m_t)[1]
            date_to = datetime.date(y_t, m_t, last_day)
        except ValueError:
            pass
    elif year_from and month_from and not year_to and not month_to:
        # Si sólo se especificó un mes y año concretos (desde = hasta)
        try:
            y_t = int(year_from)
            m_t = int(month_from)
            last_day = calendar.monthrange(y_t, m_t)[1]
            date_to = datetime.date(y_t, m_t, last_day)
        except ValueError:
            pass

    if date_from:
        orders = orders.filter(order_date__gte=date_from)
    if date_to:
        orders = orders.filter(order_date__lte=date_to)
    if active_only:
        orders = orders.exclude(status__in=['Cobrado', 'Cancelado'])
        
    if search_query:
        terms = [t for t in search_query.split() if t]
        for term in terms:
            orders = orders.filter(
                Q(id__icontains=term) |
                Q(description__icontains=term) |
                Q(client_name__icontains=term) |
                Q(notes__icontains=term) |
                Q(platform__icontains=term) |
                Q(shipping__icontains=term) |
                Q(items__description__icontains=term)
            )
        orders = orders.distinct()
            
    # Autocorrección transparente: si hay pedidos antiguos o creados sin piezas,
    # se genera automáticamente su OrderItem para que se muestren de inmediato en el Kanban.
    orders_without_items = orders.filter(items__isnull=True).exclude(status='Cancelado')
    for ord_obj in orders_without_items:
        OrderItem.objects.create(
            order=ord_obj,
            product=ord_obj.product,
            description=ord_obj.description or (ord_obj.product.title if ord_obj.product else f"Pedido #{ord_obj.id}"),
            quantity=ord_obj.quantity or 1,
            weight_grams=ord_obj.weight_grams or 0.0,
            print_time_hours=ord_obj.print_time_hours or 0.0,
            print_time_minutes=ord_obj.print_time_minutes or 0,
            extra_costs=ord_obj.extra_costs or decimal.Decimal('0.00'),
            unit_cost=ord_obj.unit_cost or decimal.Decimal('0.00'),
            total_cost=ord_obj.total_cost or decimal.Decimal('0.00'),
            unit_price=ord_obj.unit_price or decimal.Decimal('0.00'),
            price=ord_obj.price or decimal.Decimal('0.00'),
            status=ord_obj.status or 'Presupuestado',
            notes=ord_obj.notes or ''
        )

    # Kanban: Pasos solicitados -> Presupuestado - En proceso - Realizado - Enviado - Entregado - Cobrado
    active_order_items = (
        OrderItem.objects
        .select_related('order', 'order__branch', 'order__customer', 'product')
        .prefetch_related('filaments', 'order__items')
        .exclude(order__status='Cancelado')
    )
    if selected_branch:
        if selected_branch.is_main:
            active_order_items = active_order_items.filter(Q(order__branch=selected_branch) | Q(order__branch__isnull=True))
        else:
            active_order_items = active_order_items.filter(order__branch=selected_branch)
    if date_from:
        active_order_items = active_order_items.filter(order__order_date__gte=date_from)
    if date_to:
        active_order_items = active_order_items.filter(order__order_date__lte=date_to)
    if active_only:
        active_order_items = active_order_items.exclude(order__status='Cobrado').exclude(status='Cobrado')
    if search_query:
        for term in search_query.split():
            if not term:
                continue
            active_order_items = active_order_items.filter(
                Q(description__icontains=term) |
                Q(order__client_name__icontains=term) |
                Q(order__notes__icontains=term) |
                Q(order__platform__icontains=term) |
                Q(order__shipping__icontains=term) |
                Q(order__id__icontains=term)
            )

    active_items_list = list(active_order_items)
    kanban_statuses = ['Presupuestado', 'En proceso', 'Realizado', 'Enviado', 'Entregado']
    if not active_only:
        kanban_statuses.append('Cobrado')

    kanban_columns = {}
    for col_status in kanban_statuses:
        orders_map = {}
        for item in active_items_list:
            if item.status != col_status:
                continue
            oid = item.order_id
            if oid not in orders_map:
                order_items_cached = list(item.order.items.all())
                orders_map[oid] = {
                    'order': item.order,
                    'items': [],
                    'total_items_in_order': len(order_items_cached),
                    'are_all_items_realizado': item.order.are_all_items_realizado,
                    'is_all_completed': item.order.is_all_completed,
                    'group_price': 0,
                    'group_cost': 0,
                    'group_weight': 0,
                }
            orders_map[oid]['items'].append(item)
            orders_map[oid]['group_price'] += float(item.price or 0)
            orders_map[oid]['group_cost'] += float(item.total_cost or 0)
            orders_map[oid]['group_weight'] += float(item.weight_grams or 0)
            item_mins = ((item.print_time_hours or 0.0) * 60 + (item.print_time_minutes or 0)) * item.remaining_quantity
            orders_map[oid]['group_print_minutes'] = orders_map[oid].get('group_print_minutes', 0) + item_mins

        card_groups = []
        for oid, data in orders_map.items():
            data['all_items_in_this_col'] = (len(data['items']) == data['total_items_in_order'])
            if data['order'].has_vat:
                if data['all_items_in_this_col']:
                    data['group_price'] = float(data['order'].price or 0)
                else:
                    data['group_price'] = round(data['group_price'] * 1.21, 2)
            
            # Cómputo exacto de tiempo de impresión solo de las piezas en esta columna (incluye días si >= 24h)
            mins = data.get('group_print_minutes', 0)
            data['group_print_hours'] = round(mins / 60.0, 2)
            mins_int = int(round(mins))
            h = int(mins_int // 60)
            m = int(mins_int % 60)
            h_str = f"{h}h {m}m" if m > 0 else f"{h}h"
            if h >= 24:
                days = h // 24
                dh = h % 24
                d_parts = [f"{days}d"]
                if dh > 0:
                    d_parts.append(f"{dh}h")
                if m > 0:
                    d_parts.append(f"{m}m")
                data['group_print_time_str'] = f"{h_str} ({' '.join(d_parts)})"
            else:
                data['group_print_time_str'] = h_str if mins_int > 0 else "0h"
            card_groups.append(data)
            
        kanban_columns[col_status] = card_groups

    # Tabla Desglose: Una fila por cada Pedido con acordeón desplegable de sus piezas
    orders = list(
        orders
        .select_related('branch', 'customer', 'product')
        .prefetch_related('items__product', 'items__filaments')
        .order_by('-order_date', '-id')
    )

    # Cálculos globales sobre pedidos activos en memoria (evita consultas SQL repetidas)
    orders_for_stats = [o for o in orders if o.status != 'Cancelado']
    total_sales = sum((o.price or decimal.Decimal('0.00')) for o in orders_for_stats)
    total_costs = sum((o.total_cost or decimal.Decimal('0.00')) for o in orders_for_stats)
    total_profit = total_sales - total_costs
    avg_profit = (total_profit / len(orders_for_stats)) if orders_for_stats else 0

    # Métricas de tiempo de taller y eficiencia horaria
    total_stats_hours = sum(o.total_print_time_hours for o in orders_for_stats)
    avg_hourly_rate = (float(total_profit) / total_stats_hours) if total_stats_hours > 0 else 0.0

    # Pedidos en cola activa (Presupuestado y En proceso)
    queue_mins = sum(
        ((i.print_time_hours or 0.0) * 60 + (i.print_time_minutes or 0)) * (i.quantity or 1)
        for i in active_items_list
        if i.status in ('Presupuestado', 'En proceso')
    )
    queue_hours = round(queue_mins / 60.0, 2)

    # Recuento inicial de pedidos urgentes / con fecha límite próxima
    urgent_orders_count = sum(1 for o in orders if o.deadline_info and o.deadline_info.get('is_urgent'))

    # Serialización directa en Python para los modales (evita bucles lentos en el template)
    all_orders_data = {}
    for o in orders:
        o_items = list(o.items.all())
        all_fils = o.all_filaments
        all_orders_data[str(o.id)] = {
            'id': o.id,
            'branchSlug': o.branch.slug if o.branch else 'espana',
            'branchName': o.branch.name if o.branch else 'España',
            'clientName': o.client_name,
            'clientPhone': o.client_phone or '',
            'clientEmail': o.client_email or '',
            'clientContact': o.client_contact or '',
            'whatsappPhone': o.whatsapp_phone or '',
            'whatsappUrl': o.whatsapp_url or '',
            'orderDate': o.order_date.strftime('%d/%m/%Y') if o.order_date else '',
            'deadline': o.deadline.strftime('%d/%m/%Y') if o.deadline else '',
            'rawOrderDate': o.order_date.strftime('%Y-%m-%d') if o.order_date else '',
            'rawDeadline': o.deadline.strftime('%Y-%m-%d') if o.deadline else '',
            'handDeliveryDatetime': o.hand_delivery_datetime.strftime('%Y-%m-%dT%H:%M') if o.hand_delivery_datetime else '',
            'handDeliveryDisplay': o.hand_delivery_datetime.strftime('%d/%m/%Y %H:%M') if o.hand_delivery_datetime else '',
            'googleCalendarEventId': o.google_calendar_event_id or '',
            'status': o.status,
            'hideUntilApproved': bool(o.hide_until_approved),
            'platform': o.platform or '',
            'shipping': o.shipping or '',
            'notes': o.notes or '',
            'hasVat': bool(o.has_vat),
            'hasIrpf': bool(o.has_irpf),
            'price': float(o.price or 0),
            'totalCost': float(o.total_cost or 0),
            'profit': float(o.profit or 0),
            'totalWeight': float(o.total_weight_calc or 0),
            'totalPrintTimeStr': o.total_print_time_str,
            'totalItemsCount': int(o.total_items_count or 1),
            'depositAmount': float(o.deposit_amount or 0),
            'depositMethod': o.deposit_method or '',
            'finalPaymentMethod': o.final_payment_method or '',
            'isPaid': bool(o.is_fully_paid),
            'paymentNotes': o.payment_notes or '',
            'customerId': o.customer_id,
            'customerName': o.customer.name if o.customer else '',
            'customerNotes': o.customer.notes if o.customer and o.customer.notes else '',
            'shippingAddress': o.shipping_address or '',
            'shippingPostalCode': o.shipping_postal_code or '',
            'shippingCity': o.shipping_city or '',
            'shippingProvince': o.shipping_province or '',
            'formattedShippingAddress': o.formatted_shipping_address or '',
            'correosService': o.correos_service or 'carta_certificada',
            'correosTrackingNumber': o.correos_tracking_number or '',
            'correosTrackingUrl': o.correos_tracking_url or '',
            'trackingCarrier': o.tracking_carrier,
            'trackingCarrierLabel': o.tracking_carrier_label,
            'trackingUrl': o.tracking_url or '',
            'shippingLabelUrl': reverse('order_shipping_label', args=[o.id]) if o.shipping_label else '',
            'shippingLabelName': o.shipping_label_name,
            'shippingLabelIsPdf': (o.shipping_label_extension == 'pdf'),
            'shippingWeightGrams': float(o.shipping_weight_grams or 0),
            'totalShippingWeightGrams': float(o.total_shipping_weight_grams or 0),
            'shippingPkgLength': float(getattr(o, 'shipping_pkg_length', 0) or 0),
            'shippingPkgWidth': float(getattr(o, 'shipping_pkg_width', 0) or 0),
            'shippingPkgHeight': float(getattr(o, 'shipping_pkg_height', 0) or 0),
            'shippingCostEstimated': float(o.shipping_cost_estimated or 0),
            'shippingCostPaidBy': o.shipping_cost_paid_by or 'client',
            'includeShippingInTotal': bool(o.include_shipping_in_total),
            'allFilaments': [{
                'id': f.id,
                'code': f.code,
                'brand': f.brand,
                'material': f.material,
                'colorName': f.color_name,
                'colorHex': f.color_hex,
                'displayName': f.display_name,
            } for f in all_fils],
            'items': [{
                'id': it.id,
                'productId': it.product_id,
                'productName': it.product.title if it.product else '',
                'description': it.description,
                'imageUrl': it.product.main_image.url if (it.product and it.product.main_image) else None,
                'quantity': int(it.quantity or 1),
                'completedQuantity': int(it.completed_quantity or 0),
                'remainingQuantity': int(it.remaining_quantity),
                'weight': float(it.weight_grams or 0),
                'hours': float(it.print_time_hours or 0),
                'mins': int(it.print_time_minutes or 0),
                'extra': float(it.extra_costs or 0),
                'unitCost': float(it.unit_cost or 0),
                'totalCost': float(it.total_cost or 0),
                'unitPrice': float(it.unit_price or 0),
                'totalPrice': float(it.price or 0),
                'status': it.status or o.status,
                'notes': it.notes or '',
                'wallapopAdTitle': it.product.wallapop_ad_title if it.product else '',
                'wallapopAdText': it.product.wallapop_ad_text if it.product else '',
                'vintedAdTitle': it.product.vinted_ad_title if it.product else '',
                'vintedAdText': it.product.vinted_ad_text if it.product else '',
                'filaments': [{
                    'id': f.id,
                    'code': f.code,
                    'brand': f.brand,
                    'material': f.material,
                    'colorName': f.color_name,
                    'colorHex': f.color_hex,
                    'displayName': f.display_name,
                } for f in it.filaments.all()],
            } for it in o_items],
        }

    branch_filaments = list(
        Filament.objects.filter(branch=selected_branch, is_active=True).order_by('code')
        if selected_branch
        else Filament.objects.filter(is_active=True).order_by('code')
    )
    cached_categories = cache.get_or_set(
        'proprint3d:all_categories',
        lambda: list(Category.objects.all().order_by('name')),
        300,
    )

    prev_period_kpis = None
    if date_from and date_to and date_to >= date_from:
        def _shift_months(d, delta_months):
            m_idx = (d.year * 12 + (d.month - 1)) - delta_months
            ny, nm = divmod(m_idx, 12)
            nm += 1
            nd = min(d.day, calendar.monthrange(ny, nm)[1])
            return datetime.date(ny, nm, nd)

        is_full_months = (
            date_from.day == 1
            and date_to.day == calendar.monthrange(date_to.year, date_to.month)[1]
        )
        if is_full_months:
            months_span = (date_to.year - date_from.year) * 12 + (date_to.month - date_from.month) + 1
            prev_from = _shift_months(date_from, months_span)
            prev_to_base = _shift_months(date_from, 1)
            prev_to = datetime.date(
                prev_to_base.year,
                prev_to_base.month,
                calendar.monthrange(prev_to_base.year, prev_to_base.month)[1],
            )
        else:
            span_days = (date_to - date_from).days + 1
            prev_to = date_from - datetime.timedelta(days=1)
            prev_from = prev_to - datetime.timedelta(days=span_days - 1)

        prev_qs = Order.objects.filter(
            order_date__gte=prev_from,
            order_date__lte=prev_to,
        ).exclude(status='Cancelado')
        if selected_branch:
            if selected_branch.is_main:
                prev_qs = prev_qs.filter(Q(branch=selected_branch) | Q(branch__isnull=True))
            else:
                prev_qs = prev_qs.filter(branch=selected_branch)

        prev_all_orders = list(prev_qs)
        prev_confirmed = [po for po in prev_all_orders if po.status != 'Presupuestado']
        prev_period_kpis = {
            'label': f"{prev_from.strftime('%d/%m/%Y')} - {prev_to.strftime('%d/%m/%Y')}",
            'all': {
                'orders': len(prev_all_orders),
                'sales': round(sum(float(po.price or 0) for po in prev_all_orders), 2),
                'profit': round(sum(float(po.profit or 0) for po in prev_all_orders), 2),
            },
            'confirmed': {
                'orders': len(prev_confirmed),
                'sales': round(sum(float(po.price or 0) for po in prev_confirmed), 2),
                'profit': round(sum(float(po.profit or 0) for po in prev_confirmed), 2),
            },
        }

    context = {
        'orders': orders,
        'all_orders_data': all_orders_data,
        'prev_period_kpis_json': json.dumps(prev_period_kpis),
        'kanban_columns': kanban_columns,
        'search_query': search_query,
        'active_only': active_only,
        'year_from': year_from,
        'month_from': month_from,
        'year_to': year_to,
        'month_to': month_to,
        'total_sales': total_sales,
        'total_costs': total_costs,
        'total_profit': total_profit,
        'avg_profit': avg_profit,
        'avg_hourly_rate': avg_hourly_rate,
        'queue_hours': queue_hours,
        'urgent_orders_count': urgent_orders_count,
        'payment_methods': [c[0] for c in Order.PAYMENT_METHOD_CHOICES],
        'status_choices': [c[0] for c in Order.STATUS_CHOICES],
        'platform_choices': Order.PLATFORM_CHOICES,
        'shipping_choices': Order.SHIPPING_CHOICES,
        'correos_services': CORREOS_SERVICES,
        'customers': _filter_customers_by_branch(Customer.objects.all(), selected_branch).order_by('-updated_at')[:50],
        'products_with_id': [],
        'products_json': '[]',
        'pending_catalog_count': Product.objects.filter(is_active=False, catalog_status='pending').count(),
        'categories': cached_categories,
        'selected_branch': selected_branch,
        'selected_branch_slug': selected_branch_slug,
        'user_branch': user_branch,
        'crm_branches': crm_branches,
        'is_all_branches_view': bool(is_superuser and selected_branch_slug == 'all'),
        'is_superuser': is_superuser,
        'auto_whatsapp_popup': bool(getattr(getattr(request.user, 'profile', None), 'auto_whatsapp_popup', True)),
        'branch_filaments': branch_filaments,
        'filaments_json': json.dumps([{
            'id': f.id,
            'code': f.code,
            'brand': f.brand,
            'material': f.material,
            'color_name': f.color_name,
            'color_hex': f.color_hex,
            'display_name': f.display_name,
            'spools_closed': f.spools_closed,
            'spools_opened': f.spools_opened,
            'is_low_stock': f.is_low_stock
        } for f in branch_filaments]),
    }
    
    return render(request, 'crm_dashboard.html', context)

def _serialize_catalog_products_lite():
    """Serializa los productos activos y pendientes para los selectores internos del CRM."""
    products_qs = Product.objects.filter(
        Q(is_active=True) | Q(catalog_status='pending')
    ).prefetch_related('categories').order_by('title')
    return [{
        'id': p.id,
        'title': p.title,
        'price': float(p.price),
        'sale_price': float(p.sale_price) if p.sale_price else None,
        'is_on_sale': p.is_on_sale,
        'is_pending': (p.catalog_status == 'pending'),
        'weight_grams': p.weight_grams or 0.0,
        'print_time_hours': p.print_time_hours or 0.0,
        'print_time_minutes': p.print_time_minutes or 0,
        'extra_costs': float(p.extra_costs or 0.0),
        'image_url': p.main_image.url if p.main_image else None,
        'category_name': p.category_names or ('Pendiente' if p.catalog_status == 'pending' else 'Catálogo'),
    } for p in products_qs]


@staff_member_required
def crm_catalog_products_api(request):
    """Carga diferida del catálogo para el autocompletado del modal de edición del CRM."""
    return JsonResponse({'success': True, 'products': _serialize_catalog_products_lite()})


@staff_member_required
def toggle_order_hide_until_approved_api(request, order_id):
    """Marca o desmarca un pedido presupuestado como oculto hasta que sea aprobado."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido'}, status=405)
    try:
        data = json.loads(request.body or '{}')
        order = Order.objects.get(id=order_id)
        if not request.user.is_superuser and hasattr(request.user, 'profile') and request.user.profile.branch:
            if order.branch and order.branch != request.user.profile.branch:
                return JsonResponse({'success': False, 'error': 'No tienes permisos para modificar este pedido de otra sede.'}, status=403)
        if 'hide' in data:
            order.hide_until_approved = bool(data['hide'])
        else:
            order.hide_until_approved = not order.hide_until_approved
        order.save(update_fields=['hide_until_approved'])
        return JsonResponse({'success': True, 'order_id': order.id, 'hide_until_approved': order.hide_until_approved})
    except Order.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Pedido no encontrado'}, status=404)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@staff_member_required
def toggle_user_auto_whatsapp_api(request):
    """Guarda la preferencia de usuario para mostrar o no el pop-up de WhatsApp al cambiar de estado."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido'}, status=405)
    try:
        data = json.loads(request.body or '{}')
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        if 'enabled' in data:
            profile.auto_whatsapp_popup = bool(data['enabled'])
        else:
            profile.auto_whatsapp_popup = not profile.auto_whatsapp_popup
        profile.save(update_fields=['auto_whatsapp_popup'])
        return JsonResponse({'success': True, 'auto_whatsapp_popup': profile.auto_whatsapp_popup})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@staff_member_required
def update_order_status_api(request, order_id):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            new_status = data.get('status')
            order = Order.objects.get(id=order_id)
            if not request.user.is_superuser and hasattr(request.user, 'profile') and request.user.profile.branch:
                if order.branch and order.branch != request.user.profile.branch:
                    return JsonResponse({'success': False, 'error': 'No tienes permisos para modificar este pedido de otra sede.'}, status=403)
            if new_status in [s[0] for s in Order.STATUS_CHOICES]:
                order.status = new_status
                if new_status != 'Presupuestado' and order.hide_until_approved:
                    order.hide_until_approved = False
                order.update_status_dates(new_status)
                order.save()
                # Sincronizar todas las piezas del pedido a este nuevo estado
                order.items.all().update(status=new_status)
                return JsonResponse({
                    'success': True,
                    'status': order.status,
                    'shipped_date': order.shipped_date.strftime('%d/%m/%Y') if order.shipped_date else None,
                    'delivered_date': order.delivered_date.strftime('%d/%m/%Y') if order.delivered_date else None,
                    'paid_date': order.paid_date.strftime('%d/%m/%Y') if order.paid_date else None,
                })
            return JsonResponse({'success': False, 'error': 'Estado inválido'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@staff_member_required
def update_item_status_api(request, item_id):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            new_status = data.get('status')
            item = OrderItem.objects.select_related('order').get(id=item_id)
            if new_status in [s[0] for s in Order.STATUS_CHOICES]:
                item.status = new_status
                item.save(update_fields=['status'])
                order = item.order
                
                order_items = list(order.items.all())
                all_realizado = all(i.status == 'Realizado' for i in order_items)
                
                # Si se mueve a fases globales de envío/entrega/cobro
                if new_status in ['Enviado', 'Entregado', 'Cobrado']:
                    order.status = new_status
                    order.hide_until_approved = False
                    order.update_status_dates(new_status)
                    order.save()
                    order.items.all().update(status=new_status)
                elif all_realizado:
                    order.status = 'Realizado'
                    order.hide_until_approved = False
                    order.update_status_dates('Realizado')
                    order.save()
                elif any(i.status == 'En proceso' for i in order_items):
                    if order.status == 'Presupuestado':
                        order.status = 'En proceso'
                        order.hide_until_approved = False
                        order.save()
                elif all(i.status == 'Presupuestado' for i in order_items):
                    order.status = 'Presupuestado'
                    order.save()

                return JsonResponse({
                    'success': True,
                    'item_id': item.id,
                    'item_status': item.status,
                    'order_id': order.id,
                    'order_status': order.status,
                    'are_all_items_realizado': order.are_all_items_realizado
                })
            return JsonResponse({'success': False, 'error': 'Estado inválido'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@staff_member_required
def update_item_cost_api(request, item_id):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            new_cost = data.get('cost')
            item = OrderItem.objects.select_related('order').get(id=item_id)
            if new_cost is not None:
                import decimal
                cleaned_cost = str(new_cost).strip().replace(',', '.')
                if cleaned_cost:
                    item.total_cost = decimal.Decimal(cleaned_cost)
                    if item.quantity and item.quantity > 0:
                        item.unit_cost = item.total_cost / decimal.Decimal(str(item.quantity))
                    item.save(update_fields=['total_cost', 'unit_cost'])
                    return JsonResponse({'success': True, 'total_cost': str(item.total_cost)})
            return JsonResponse({'success': False, 'error': 'Coste inválido'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@staff_member_required
def update_item_progress_api(request, item_id):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            item = OrderItem.objects.select_related('order').get(id=item_id)
            delta = data.get('delta')
            set_val = data.get('completed_quantity')
            
            total_qty = item.quantity or 1
            if delta is not None:
                new_completed = (item.completed_quantity or 0) + int(delta)
            elif set_val is not None:
                new_completed = int(set_val)
            else:
                return JsonResponse({'success': False, 'error': 'Valor no especificado'})
            
            # Limitar entre 0 y total_qty
            item.completed_quantity = max(0, min(total_qty, new_completed))
            item.save(update_fields=['completed_quantity'])

            order = item.order
            all_order_items = list(order.items.all())
            all_items_completed = all((i.completed_quantity or 0) >= (i.quantity or 1) for i in all_order_items)

            return JsonResponse({
                'success': True,
                'item_id': item.id,
                'order_id': order.id,
                'completed_quantity': item.completed_quantity,
                'total_quantity': total_qty,
                'remaining_quantity': item.remaining_quantity,
                'is_item_fully_completed': (item.completed_quantity >= total_qty),
                'all_items_completed': all_items_completed,
                'remaining_print_time_hours': item.remaining_print_time_hours,
                'remaining_print_time_str': item.remaining_print_time_str,
            })
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@staff_member_required
def update_order_dates_api(request, order_id):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            order = Order.objects.get(id=order_id)
            def parse_date(val):
                if val:
                    return datetime.date.fromisoformat(val)
                return None
            
            if 'shipped_date' in data:
                order.shipped_date = parse_date(data['shipped_date'])
            if 'delivered_date' in data:
                order.delivered_date = parse_date(data['delivered_date'])
            if 'paid_date' in data:
                order.paid_date = parse_date(data['paid_date'])
            if 'deadline' in data:
                order.deadline = parse_date(data['deadline'])
                
            order.save()
            return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@staff_member_required
def update_order_payment_api(request, order_id):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            order = Order.objects.get(id=order_id)
            
            # Actualizar estado si se indica (por ejemplo al cobrar y finalizar)
            new_status = data.get('status')
            if new_status and new_status in dict(Order.STATUS_CHOICES):
                order.status = new_status
                order.update_status_dates(new_status)
                # Cascada a todas sus piezas
                order.items.all().update(status=new_status)
            elif data.get('mark_paid'):
                # Marcar como cobrado sin cambiar la fase actual del pedido
                order.is_paid = True
                if not order.paid_date:
                    order.paid_date = datetime.date.today()

            if 'is_paid' in data and isinstance(data['is_paid'], bool):
                order.is_paid = data['is_paid']
                if order.is_paid and not order.paid_date:
                    order.paid_date = datetime.date.today()
            
            # Datos de pagos
            if 'deposit_amount' in data:
                try:
                    raw_dep = str(data['deposit_amount']).strip().replace(',', '.')
                    order.deposit_amount = decimal.Decimal(raw_dep) if raw_dep else decimal.Decimal('0.00')
                except Exception:
                    pass
            if 'deposit_method' in data:
                order.deposit_method = data.get('deposit_method') or ''
            if 'final_payment_method' in data:
                order.final_payment_method = data.get('final_payment_method') or ''
            if 'payment_notes' in data:
                order.payment_notes = data.get('payment_notes') or ''
                
            order.save()
            
            return JsonResponse({
                'success': True,
                'status': order.status,
                'deposit_amount': float(order.deposit_amount or 0),
                'deposit_method': order.deposit_method or '',
                'final_payment_method': order.final_payment_method or '',
                'is_paid': bool(order.is_fully_paid),
                'remaining_amount': float(order.remaining_amount),
                'payment_summary': order.payment_summary_text,
                'paid_date': order.paid_date.strftime('%d/%m/%Y') if order.paid_date else ''
            })
        except Order.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Pedido no encontrado'}, status=404)
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
    return JsonResponse({'success': False, 'error': 'Método no permitido'}, status=405)

@staff_member_required
def update_order_full_api(request, order_id):
    """
    Actualiza completamente un pedido y su desglose de piezas (añadir, editar o eliminar piezas).
    """
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            order = get_object_or_404(Order, id=order_id)
            
            # Control de permisos por sede
            if not request.user.is_superuser and hasattr(request.user, 'profile') and request.user.profile.branch:
                if order.branch and order.branch != request.user.profile.branch:
                    return JsonResponse({'success': False, 'error': 'No tienes permisos para modificar este pedido de otra sede.'}, status=403)

            if request.user.is_superuser:
                if 'branch_slug' in data:
                    b = Branch.objects.filter(slug=data['branch_slug']).first()
                    if b:
                        order.branch = b
                elif 'branch_id' in data:
                    b = Branch.objects.filter(id=data['branch_id']).first()
                    if b:
                        order.branch = b

            # 1. Cabecera del pedido
            if 'client_name' in data and data['client_name'].strip():
                order.client_name = data['client_name'].strip()
            if 'client_phone' in data:
                order.client_phone = re.sub(r'\s+', '', str(data['client_phone'] or ''))
            if 'client_email' in data:
                order.client_email = data['client_email'].strip() if data['client_email'] else ''
            if 'client_contact' in data:
                order.client_contact = data['client_contact'].strip() if data['client_contact'] else ''
            if not order.client_contact and (order.client_phone or order.client_email):
                parts = [p for p in [order.client_phone, order.client_email] if p]
                order.client_contact = " · ".join(parts)
            if 'include_shipping_in_total' in data:
                order.include_shipping_in_total = bool(data['include_shipping_in_total'])
            
            order_branch = order.branch or Branch.objects.filter(is_main=True, is_active=True).first()

            # Cliente habitual / recurrente
            customer_id = data.get('customer_id')
            if customer_id:
                cand_customer = Customer.objects.filter(id=customer_id).first()
                order.customer = cand_customer if _customer_matches_branch(cand_customer, order_branch) else None
            elif 'customer_id' in data and data['customer_id'] is None:
                order.customer = None
                
            # Datos de dirección postal
            if 'shipping_address' in data:
                order.shipping_address = data['shipping_address'].strip() if data['shipping_address'] else ''
            if 'shipping_postal_code' in data:
                order.shipping_postal_code = data['shipping_postal_code'].strip() if data['shipping_postal_code'] else ''
            if 'shipping_city' in data:
                order.shipping_city = data['shipping_city'].strip() if data['shipping_city'] else ''
            if 'shipping_province' in data:
                order.shipping_province = data['shipping_province'].strip() if data['shipping_province'] else ''
                
            # Logística Correos
            if 'correos_service' in data:
                order.correos_service = data['correos_service'].strip() if data['correos_service'] else 'carta_certificada'
            if 'correos_tracking_number' in data:
                order.correos_tracking_number = data['correos_tracking_number'].strip() if data['correos_tracking_number'] else ''
            if 'shipping_cost_paid_by' in data:
                order.shipping_cost_paid_by = data['shipping_cost_paid_by']
            if 'shipping_cost_estimated' in data:
                try:
                    order.shipping_cost_estimated = decimal.Decimal(str(data['shipping_cost_estimated']).replace(',', '.'))
                except Exception:
                    pass
            if 'shipping_weight_grams' in data:
                try:
                    order.shipping_weight_grams = float(data['shipping_weight_grams']) if data['shipping_weight_grams'] is not None else None
                except (ValueError, TypeError):
                    pass
            if 'shipping_pkg_length' in data:
                try:
                    order.shipping_pkg_length = float(data['shipping_pkg_length']) if data['shipping_pkg_length'] else None
                except (ValueError, TypeError):
                    pass
            if 'shipping_pkg_width' in data:
                try:
                    order.shipping_pkg_width = float(data['shipping_pkg_width']) if data['shipping_pkg_width'] else None
                except (ValueError, TypeError):
                    pass
            if 'shipping_pkg_height' in data:
                try:
                    order.shipping_pkg_height = float(data['shipping_pkg_height']) if data['shipping_pkg_height'] else None
                except (ValueError, TypeError):
                    pass

            # Guardar / actualizar en base de datos de Clientes si se solicita
            if data.get('save_as_customer'):
                cust = order.customer
                if cust and not _customer_matches_branch(cust, order_branch):
                    cust = None
                if not cust and order.client_name:
                    cust = _filter_customers_by_branch(Customer.objects.all(), order_branch).filter(
                        name__iexact=order.client_name
                    ).first()
                if not cust:
                    cust = Customer(name=order.client_name, branch=order_branch)
                if not cust.branch and order_branch:
                    cust.branch = order_branch
                
                # Actualizar campos de contacto y envío en la ficha de cliente
                cust.name = order.client_name
                if order.client_phone:
                    cust.phone = order.client_phone
                if order.client_email:
                    cust.email = order.client_email
                elif order.client_contact:
                    if '@' in order.client_contact:
                        cust.email = order.client_contact
                    else:
                        cust.phone = order.client_contact
                if order.shipping_address:
                    cust.address = order.shipping_address
                if order.shipping_postal_code:
                    cust.postal_code = order.shipping_postal_code
                if order.shipping_city:
                    cust.city = order.shipping_city
                if order.shipping_province:
                    cust.province = order.shipping_province
                if 'customer_notes' in data:
                    cust.notes = (data.get('customer_notes') or '').strip()
                cust.save()
                order.customer = cust
            elif order.customer and 'customer_notes' in data:
                order.customer.notes = (data.get('customer_notes') or '').strip()
                order.customer.save(update_fields=['notes', 'updated_at'])

            if 'order_date' in data and data['order_date']:
                order.order_date = datetime.date.fromisoformat(data['order_date'])
            if 'deadline' in data:
                order.deadline = datetime.date.fromisoformat(data['deadline']) if data['deadline'] else None
            if 'platform' in data:
                order.platform = data['platform']
            if 'shipping' in data:
                order.shipping = data['shipping']
            if 'notes' in data:
                order.notes = data['notes']
            if 'status' in data and data['status'] in dict(Order.STATUS_CHOICES):
                order.status = data['status']
                order.update_status_dates(order.status)
            if 'has_vat' in data:
                order.has_vat = bool(data['has_vat'])
            if 'has_irpf' in data:
                order.has_irpf = bool(data['has_irpf'])
            order.save()
                
            # 2. Piezas del pedido
            pieces = data.get('pieces', [])
            if not pieces:
                return JsonResponse({'success': False, 'error': 'El pedido debe contener al menos una pieza.'}, status=400)
                
            existing_items_map = {item.id: item for item in order.items.all()}
            retained_ids = set()
            
            for p in pieces:
                pid = p.get('id')
                product_id = p.get('product_id')
                product = Product.objects.filter(id=product_id).first() if product_id else None
                desc = p.get('description', '').strip() or (product.title if product else 'Pieza a medida')
                qty = int(p.get('quantity') or 1)
                w = float(p.get('weight_grams') or 0.0)
                h = float(p.get('print_time_hours') or 0.0)
                m = int(p.get('print_time_minutes') or 0)
                extra = decimal.Decimal(str(p.get('extra_costs') or 0.00).replace(',', '.'))
                u_cost = decimal.Decimal(str(p.get('unit_cost') or 0.00).replace(',', '.'))
                t_cost = decimal.Decimal(str(p.get('total_cost') or 0.00).replace(',', '.'))
                u_price = decimal.Decimal(str(p.get('unit_price') or 0.00).replace(',', '.'))
                t_price = decimal.Decimal(str(p.get('price') or 0.00).replace(',', '.'))
                status_piece = p.get('status') or order.status
                notes_piece = p.get('notes', '').strip() if p.get('notes') else ''

                if not product and p.get('save_to_pending_catalog'):
                    product = Product.objects.filter(title__iexact=desc).first()
                    if not product:
                        product = _create_pending_product_from_piece(
                            desc, qty, w, h, m, extra, u_price, t_price, notes_piece
                        )

                filament_ids = p.get('filament_ids', [])

                if pid and int(pid) in existing_items_map:
                    itm = existing_items_map[int(pid)]
                    itm.product = product
                    itm.description = desc
                    itm.quantity = qty
                    itm.weight_grams = w
                    itm.print_time_hours = h
                    itm.print_time_minutes = m
                    itm.extra_costs = extra
                    itm.unit_cost = u_cost
                    itm.total_cost = t_cost
                    itm.unit_price = u_price
                    itm.price = t_price
                    itm.status = status_piece
                    itm.notes = notes_piece
                    itm.save()
                    if filament_ids is not None:
                        itm.filaments.set(filament_ids)
                    retained_ids.add(itm.id)
                else:
                    new_itm = OrderItem.objects.create(
                        order=order,
                        product=product,
                        description=desc,
                        quantity=qty,
                        weight_grams=w,
                        print_time_hours=h,
                        print_time_minutes=m,
                        extra_costs=extra,
                        unit_cost=u_cost,
                        total_cost=t_cost,
                        unit_price=u_price,
                        price=t_price,
                        status=status_piece,
                        notes=notes_piece
                    )
                    if filament_ids:
                        new_itm.filaments.set(filament_ids)
                    retained_ids.add(new_itm.id)
                    
            # Eliminar piezas que se hayan borrado desde el modal
            to_delete = set(existing_items_map.keys()) - retained_ids
            if to_delete:
                OrderItem.objects.filter(id__in=to_delete, order=order).delete()
                
            # 3. Recalcular totales desde las piezas
            order.update_totals_from_items()

            # Permitir precio total personalizado o con descuento manual desde el editor
            raw_custom_total = data.get('custom_total_price')
            if raw_custom_total is not None and str(raw_custom_total).strip() != '':
                try:
                    custom_p = decimal.Decimal(str(raw_custom_total).strip().replace(',', '.'))
                    if custom_p >= 0:
                        custom_p = round(custom_p, 2)
                        u_p = round(custom_p / order.quantity, 2) if order.quantity and order.quantity > 0 else custom_p
                        Order.objects.filter(pk=order.pk).update(price=custom_p, unit_price=u_p)
                        order.refresh_from_db()
                        order._clear_cached_properties()
                except Exception:
                    pass
            
            # Ajustar estado consolidado del pedido según sus piezas
            all_piece_statuses = list(order.items.values_list('status', flat=True))
            if all(s == 'Cobrado' for s in all_piece_statuses):
                order.status = 'Cobrado'
            elif all(s in ['Cobrado', 'Entregado'] for s in all_piece_statuses):
                order.status = 'Entregado'
            elif all(s in ['Cobrado', 'Entregado', 'Enviado'] for s in all_piece_statuses):
                order.status = 'Enviado'
            elif all(s in ['Cobrado', 'Entregado', 'Enviado', 'Realizado'] for s in all_piece_statuses):
                order.status = 'Realizado'
            elif any(s in ['En proceso', 'Realizado', 'Enviado', 'Entregado', 'Cobrado'] for s in all_piece_statuses):
                if order.status == 'Presupuestado':
                    order.status = 'En proceso'
                    
            order.update_status_dates(order.status)
            order.save()
            
            return JsonResponse({'success': True, 'order_id': order.id})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
    return JsonResponse({'success': False, 'error': 'Método no permitido'}, status=405)

@staff_member_required
def delete_order_api(request, order_id):
    """
    Elimina permanentemente un pedido y todas sus piezas asociadas.
    """
    if request.method == 'POST':
        try:
            order = get_object_or_404(Order, id=order_id)
            if not request.user.is_superuser and hasattr(request.user, 'profile') and request.user.profile.branch:
                if order.branch and order.branch != request.user.profile.branch:
                    return JsonResponse({'success': False, 'error': 'No tienes permisos para eliminar este pedido de otra sede.'}, status=403)
            order.delete()
            return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
    return JsonResponse({'success': False, 'error': 'Método no permitido'}, status=405)

@staff_member_required
def update_order_cost_api(request, order_id):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            new_cost = data.get('cost')
            order = Order.objects.get(id=order_id)
            if new_cost is not None:
                import decimal
                cleaned_cost = str(new_cost).strip().replace(',', '.')
                if cleaned_cost:
                    order.total_cost = decimal.Decimal(cleaned_cost)
                    if order.quantity and order.quantity > 0:
                        order.unit_cost = order.total_cost / decimal.Decimal(str(order.quantity))
                    order.save()
                    return JsonResponse({'success': True})
            return JsonResponse({'success': False, 'error': 'Coste inválido'})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Método no permitido'})

@staff_member_required
def check_product_title_api(request):
    """Verifica si un producto con este título ya existe."""
    title = request.GET.get('title', '')
    if not title:
        return JsonResponse({'exists': False})
    exists = Product.objects.filter(title__iexact=title).exists()
    return JsonResponse({'exists': exists})

@staff_member_required
def toggle_sale_api(request, slug):
    if request.method == 'POST':
        product = get_object_or_404(Product, slug=slug)
        product.is_on_sale = 'is_on_sale' in request.POST
        product.save()
        return redirect('product_detail', slug=slug)
    return redirect('catalog')

@staff_member_required
def toggle_active_api(request, slug):
    """Oculta o muestra un producto del catálogo público."""
    if request.method == 'POST':
        product = get_object_or_404(Product, slug=slug)
        product.is_active = not product.is_active
        product.save()
        return redirect('product_detail', slug=slug)
    return redirect('catalog')

@staff_member_required
def product_delete_view(request, slug):
    """Elimina permanentemente un producto."""
    product = get_object_or_404(Product, slug=slug)
    if request.method == 'POST':
        product.delete()
        return redirect('catalog')
    # GET: Mostrar confirmación si se accede directamente
    return redirect('product_detail', slug=slug)

@staff_member_required
def product_image_delete_api(request, image_id):
    """Elimina una imagen de galería."""
    if request.method == 'POST':
        img = get_object_or_404(ProductImage, id=image_id)
        product_slug = img.product.slug
        img.image.delete(save=False)
        img.delete()
        return JsonResponse({'success': True})
    return JsonResponse({'success': False, 'error': 'Método no permitido'}, status=405)

@staff_member_required
def get_product_price_api(request, product_id):
    """Devuelve el precio de un producto para el formulario de pedido."""
    try:
        product = Product.objects.get(id=product_id)
        price = float(product.sale_price if product.is_on_sale and product.sale_price else product.price)
        return JsonResponse({'success': True, 'price': price, 'title': product.title})
    except Product.DoesNotExist:
        return JsonResponse({'success': False})

from django import forms

class SmartOrderForm(forms.ModelForm):
    smart_product_name = forms.CharField(
        label="Producto o Descripción Libre",
        required=True,
        help_text="Selecciona del catálogo o escribe un nombre nuevo.",
        widget=forms.TextInput(attrs={'class': 'form-input w-full rounded-md bg-gray-50 dark:bg-gray-800 text-gray-900 dark:text-white border-gray-300 dark:border-gray-700 focus:border-primary', 'list': 'products-datalist', 'placeholder': 'Escribe o selecciona del catálogo...'})
    )

    platform = forms.ChoiceField(
        choices=[('', 'Selecciona plataforma...')] + Order.PLATFORM_CHOICES,
        required=False,
        label="Plataforma",
        initial=''
    )

    shipping = forms.ChoiceField(
        choices=[('', 'Selecciona método de envío...')] + Order.SHIPPING_CHOICES,
        required=False,
        label="Método de Envío",
        initial=''
    )

    class Meta:
        model = Order
        fields = [
            'client_name', 'client_phone', 'client_email', 'client_contact', 'customer', 'order_date', 'deadline', 'status', 'quantity', 
            'weight_grams', 'print_time_hours', 'print_time_minutes', 'extra_costs',
            'unit_cost', 'total_cost', 'unit_price', 'price',
            'shipped_date', 'delivered_date', 'paid_date',
            'platform', 'shipping', 'notes',
            'has_vat', 'has_irpf',
            'deposit_amount', 'deposit_method', 'final_payment_method', 'payment_notes',
            'shipping_address', 'shipping_postal_code', 'shipping_city', 'shipping_province',
            'correos_service', 'tracking_number', 'shipping_cost', 'shipping_cost_paid_by',
            'shipping_package_weight', 'include_shipping_in_total'
        ]
        widgets = {
            'client_phone': forms.TextInput(attrs={'placeholder': 'Ej. 612 34 56 78'}),
            'client_email': forms.EmailInput(attrs={'placeholder': 'Ej. cliente@gmail.com'}),
            'client_contact': forms.TextInput(attrs={'placeholder': 'Email, teléfono o usuario de contacto'}),
            'shipping_address': forms.TextInput(attrs={'placeholder': 'Calle, número, piso, puerta...'}),
            'shipping_postal_code': forms.TextInput(attrs={'placeholder': 'Ej. 08186'}),
            'shipping_city': forms.TextInput(attrs={'placeholder': 'Ej. Lliçà d\'Amunt'}),
            'shipping_province': forms.TextInput(attrs={'placeholder': 'Ej. Barcelona'}),
            'tracking_number': forms.TextInput(attrs={'placeholder': 'Ej. PK012345678ES o 77594481'}),
            'shipping_cost': forms.NumberInput(attrs={'step': '0.01', 'placeholder': '0.00'}),
            'shipping_package_weight': forms.NumberInput(attrs={'placeholder': '100'}),
            'order_date': forms.DateInput(attrs={'type': 'date'}),
            'deadline': forms.DateInput(attrs={'type': 'date'}),
            'shipped_date': forms.DateInput(attrs={'type': 'date'}),
            'delivered_date': forms.DateInput(attrs={'type': 'date'}),
            'paid_date': forms.DateInput(attrs={'type': 'date'}),
            'deposit_amount': forms.NumberInput(attrs={'step': '0.01', 'placeholder': '0.00'}),
            'payment_notes': forms.TextInput(attrs={'placeholder': 'Ej. Pagado 20€ Bizum señal...'}),
            'weight_grams': forms.NumberInput(attrs={'step': 'any', 'placeholder': '0'}),
            'print_time_hours': forms.NumberInput(attrs={'step': 'any', 'placeholder': '0'}),
            'print_time_minutes': forms.NumberInput(attrs={'step': '1', 'min': '0', 'max': '59', 'placeholder': '0'}),
            'extra_costs': forms.NumberInput(attrs={'step': '0.01', 'placeholder': '0.00'}),
            'unit_cost': forms.NumberInput(attrs={'step': '0.01', 'placeholder': '0.00'}),
            'total_cost': forms.NumberInput(attrs={'step': '0.01', 'placeholder': '0.00'}),
            'unit_price': forms.NumberInput(attrs={'step': '0.01', 'placeholder': '0.00'}),
            'price': forms.NumberInput(attrs={'step': '0.01', 'placeholder': '0.00'}),
            'notes': forms.Textarea(attrs={'rows': 2, 'placeholder': 'Color, material, detalles especiales...'}),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['client_contact'].required = False
        if 'client_phone' in self.fields:
            self.fields['client_phone'].required = False
        if 'client_email' in self.fields:
            self.fields['client_email'].required = False
        if 'include_shipping_in_total' in self.fields:
            self.fields['include_shipping_in_total'].required = False
        self.fields['price'].required = False
        self.fields['unit_price'].required = False
        self.fields['weight_grams'].required = False
        self.fields['print_time_hours'].required = False
        self.fields['print_time_minutes'].required = False
        self.fields['extra_costs'].required = False
        self.fields['unit_cost'].required = False
        self.fields['total_cost'].required = False
        self.fields['deadline'].required = False
        self.fields['shipped_date'].required = False
        self.fields['delivered_date'].required = False
        self.fields['paid_date'].required = False
        self.fields['notes'].required = False
        self.fields['deposit_amount'].required = False
        self.fields['deposit_method'].required = False
        self.fields['final_payment_method'].required = False
        self.fields['payment_notes'].required = False
        if 'customer' in self.fields:
            self.fields['customer'].required = False
        if 'shipping_address' in self.fields:
            self.fields['shipping_address'].required = False
        if 'shipping_postal_code' in self.fields:
            self.fields['shipping_postal_code'].required = False
        if 'shipping_city' in self.fields:
            self.fields['shipping_city'].required = False
        if 'shipping_province' in self.fields:
            self.fields['shipping_province'].required = False
        if 'correos_service' in self.fields:
            self.fields['correos_service'].required = False
        if 'tracking_number' in self.fields:
            self.fields['tracking_number'].required = False
        if 'shipping_cost' in self.fields:
            self.fields['shipping_cost'].required = False
        if 'shipping_cost_paid_by' in self.fields:
            self.fields['shipping_cost_paid_by'].required = False
        if 'shipping_package_weight' in self.fields:
            self.fields['shipping_package_weight'].required = False
        
        # Add Tailwind classes dynamically
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.update({'class': 'form-input w-full rounded-md bg-gray-50 dark:bg-gray-800 text-gray-900 dark:text-white border-gray-300 dark:border-gray-700 focus:border-primary'})

@staff_member_required
def order_create_view(request):
    import json
    import decimal

    # 1. Determinar sede inicial/activa
    initial_branch_slug = request.GET.get('branch') or request.session.get('crm_branch_slug') or request.session.get('branch_slug')
    target_branch = None
    if initial_branch_slug and initial_branch_slug != 'all':
        target_branch = Branch.objects.filter(slug=initial_branch_slug, is_active=True).first()

    if not target_branch:
        if hasattr(request.user, 'profile') and request.user.profile.branch and not request.user.is_superuser:
            target_branch = request.user.profile.branch
        else:
            target_branch = Branch.objects.filter(is_main=True, is_active=True).first() or Branch.objects.first()

    if target_branch:
        request.session['branch_slug'] = target_branch.slug
        if request.user.is_superuser:
            request.session['crm_branch_slug'] = target_branch.slug

    if request.method == 'POST':
        pieces_json = request.POST.get('pieces_json', '').strip()
        client_name = request.POST.get('client_name', '').strip()
        client_phone = re.sub(r'\s+', '', request.POST.get('client_phone', ''))
        client_email = request.POST.get('client_email', '').strip()
        client_contact = request.POST.get('client_contact', '').strip()
        if not client_contact:
            parts = [p for p in [client_phone, client_email] if p]
            if parts:
                client_contact = " · ".join(parts)
        order_date = request.POST.get('order_date')
        deadline = request.POST.get('deadline') or None
        platform = request.POST.get('platform', '').strip()
        shipping = request.POST.get('shipping', '').strip()
        notes = request.POST.get('notes', '').strip()
        include_shipping_in_total = request.POST.get('include_shipping_in_total') in ['true', 'on', '1', True]
        
        parsed_pieces = []
        if pieces_json:
            try:
                parsed_pieces = json.loads(pieces_json)
            except Exception:
                parsed_pieces = []
                
        initial_status = request.POST.get('status', 'Presupuestado').strip() or 'Presupuestado'
        if initial_status not in dict(Order.STATUS_CHOICES):
            initial_status = 'Presupuestado'

        has_vat = request.POST.get('has_vat') in ['true', 'on', '1', True]
        has_irpf = request.POST.get('has_irpf') in ['true', 'on', '1', True]

        raw_dep = request.POST.get('deposit_amount', '').strip().replace(',', '.')
        try:
            deposit_val = decimal.Decimal(raw_dep) if raw_dep else decimal.Decimal('0.00')
        except Exception:
            deposit_val = decimal.Decimal('0.00')
        deposit_method_val = request.POST.get('deposit_method', '').strip()
        final_payment_method_val = request.POST.get('final_payment_method', '').strip()
        payment_notes_val = request.POST.get('payment_notes', '').strip()

        # Cliente y logística
        customer_id = request.POST.get('customer_id', '').strip()
        customer = Customer.objects.filter(id=customer_id).first() if customer_id else None
        shipping_address = request.POST.get('shipping_address', '').strip()
        shipping_postal_code = request.POST.get('shipping_postal_code', '').strip()
        shipping_city = request.POST.get('shipping_city', '').strip()
        shipping_province = request.POST.get('shipping_province', '').strip()
        correos_service = request.POST.get('correos_service', 'carta_certificada').strip() or 'carta_certificada'
        correos_tracking = request.POST.get('correos_tracking_number', '').strip()
        shipping_cost_paid_by = request.POST.get('shipping_cost_paid_by', 'client').strip()
        
        raw_ship_cost = request.POST.get('shipping_cost_estimated', '').strip().replace(',', '.')
        try:
            ship_cost_val = decimal.Decimal(raw_ship_cost) if raw_ship_cost else decimal.Decimal('0.00')
        except Exception:
            ship_cost_val = decimal.Decimal('0.00')

        save_as_cust = request.POST.get('save_as_customer') in ['true', 'on', '1', True]
        customer_notes = request.POST.get('customer_notes', '').strip()
        submission_token = request.POST.get('submission_token', '').strip() or None
        uploaded_shipping_label = request.FILES.get('shipping_label')

        if submission_token:
            existing_order = Order.objects.select_related('branch').filter(submission_token=submission_token).first()
            if existing_order:
                if existing_order.branch:
                    request.session['crm_branch_slug'] = existing_order.branch.slug
                    request.session['branch_slug'] = existing_order.branch.slug
                    return redirect(f"{reverse('crm_dashboard')}?branch={existing_order.branch.slug}")
                return redirect('crm_dashboard')
        
        # Determinar la sucursal del nuevo pedido
        assigned_branch = None
        post_slug = request.POST.get('branch_slug', '').strip().lower()
        post_id = request.POST.get('branch_id', '').strip()

        if post_slug:
            assigned_branch = Branch.objects.filter(slug=post_slug, is_active=True).first()
        elif post_id:
            assigned_branch = Branch.objects.filter(id=post_id, is_active=True).first()

        if not assigned_branch and not request.user.is_superuser:
            if hasattr(request.user, 'profile') and request.user.profile.branch:
                assigned_branch = request.user.profile.branch

        if not assigned_branch:
            assigned_branch = target_branch

        if not assigned_branch:
            assigned_branch = Branch.objects.filter(is_main=True).first()

        if customer and not _customer_matches_branch(customer, assigned_branch):
            customer = None

        if save_as_cust and client_name:
            if not customer:
                customer = _filter_customers_by_branch(Customer.objects.all(), assigned_branch).filter(
                    name__iexact=client_name
                ).first()
            if not customer:
                customer = Customer(name=client_name, branch=assigned_branch)
            customer.name = client_name
            if not customer.branch:
                customer.branch = assigned_branch
            if client_phone:
                customer.phone = client_phone
            if client_email:
                customer.email = client_email
            elif client_contact:
                if '@' in client_contact:
                    customer.email = client_contact
                else:
                    customer.phone = client_contact
            if shipping_address:
                customer.address = shipping_address
            if shipping_postal_code:
                customer.postal_code = shipping_postal_code
            if shipping_city:
                customer.city = shipping_city
            if shipping_province:
                customer.province = shipping_province
            if 'customer_notes' in request.POST:
                customer.notes = customer_notes
            customer.save()
        elif customer and 'customer_notes' in request.POST:
            customer.notes = customer_notes
            customer.save(update_fields=['notes', 'updated_at'])

        if client_name and order_date and parsed_pieces:
            try:
                with transaction.atomic():
                    order = Order.objects.create(
                        branch=assigned_branch,
                        client_name=client_name,
                        client_contact=client_contact,
                        client_phone=client_phone,
                        client_email=client_email,
                        customer=customer,
                        order_date=order_date,
                        deadline=deadline,
                        platform=platform,
                        shipping=shipping,
                        shipping_address=shipping_address,
                        shipping_postal_code=shipping_postal_code,
                        shipping_city=shipping_city,
                        shipping_province=shipping_province,
                        correos_service=correos_service,
                        tracking_number=correos_tracking,
                        shipping_label=uploaded_shipping_label,
                        shipping_cost=ship_cost_val,
                        shipping_cost_paid_by=shipping_cost_paid_by,
                        include_shipping_in_total=include_shipping_in_total,
                        notes=notes,
                        status=initial_status,
                        has_vat=has_vat,
                        has_irpf=has_irpf,
                        deposit_amount=deposit_val,
                        deposit_method=deposit_method_val,
                        final_payment_method=final_payment_method_val,
                        payment_notes=payment_notes_val,
                        submission_token=submission_token,
                    )

                    for p in parsed_pieces:
                        prod_id = p.get('product_id')
                        product = None
                        if prod_id:
                            try:
                                product = Product.objects.filter(id=int(prod_id)).first()
                            except (ValueError, TypeError):
                                product = None
                        desc = p.get('description') or (product.title if product else 'Pieza a medida')
                        if not product and desc:
                            product = Product.objects.filter(title__iexact=desc).first()

                        qty = int(p.get('quantity') or 1)
                        weight = float(p.get('weight_grams') or 0.0)
                        h = float(p.get('print_time_hours') or 0.0)
                        m = int(p.get('print_time_minutes') or 0)
                        extra = decimal.Decimal(str(p.get('extra_costs') or 0.00).replace(',', '.'))
                        u_cost = decimal.Decimal(str(p.get('unit_cost') or 0.00).replace(',', '.'))
                        t_cost = decimal.Decimal(str(p.get('total_cost') or 0.00).replace(',', '.'))
                        u_price = decimal.Decimal(str(p.get('unit_price') or 0.00).replace(',', '.'))
                        t_price = decimal.Decimal(str(p.get('price') or 0.00).replace(',', '.'))
                        notes_piece = p.get('notes', '').strip() if p.get('notes') else ''

                        if not product and p.get('save_to_pending_catalog'):
                            product = _create_pending_product_from_piece(
                                desc, qty, weight, h, m, extra, u_price, t_price, notes_piece
                            )

                        new_item = OrderItem.objects.create(
                            order=order,
                            product=product,
                            description=desc,
                            quantity=qty,
                            weight_grams=weight,
                            print_time_hours=h,
                            print_time_minutes=m,
                            extra_costs=extra,
                            unit_cost=u_cost,
                            total_cost=t_cost if t_cost > 0 else (u_cost * qty),
                            unit_price=u_price,
                            price=t_price if t_price > 0 else (u_price * qty),
                            status=initial_status,
                            notes=notes_piece
                        )
                        filament_ids = p.get('filament_ids', [])
                        if filament_ids:
                            new_item.filaments.set(filament_ids)

                    order.update_totals_from_items()

                    raw_custom_total = request.POST.get('custom_total_price', '').strip()
                    if raw_custom_total:
                        try:
                            custom_p = decimal.Decimal(raw_custom_total.replace(',', '.'))
                            if custom_p >= 0:
                                custom_p = round(custom_p, 2)
                                u_p = round(custom_p / order.quantity, 2) if order.quantity and order.quantity > 0 else custom_p
                                Order.objects.filter(pk=order.pk).update(price=custom_p, unit_price=u_p)
                        except Exception:
                            pass
            except IntegrityError:
                if submission_token:
                    existing_order = Order.objects.select_related('branch').filter(submission_token=submission_token).first()
                    if existing_order:
                        if existing_order.branch:
                            request.session['crm_branch_slug'] = existing_order.branch.slug
                            request.session['branch_slug'] = existing_order.branch.slug
                            return redirect(f"{reverse('crm_dashboard')}?branch={existing_order.branch.slug}")
                        return redirect('crm_dashboard')
                raise
            if assigned_branch:
                request.session['crm_branch_slug'] = assigned_branch.slug
                request.session['branch_slug'] = assigned_branch.slug
                return redirect(f"{reverse('crm_dashboard')}?branch={assigned_branch.slug}")
            return redirect('crm_dashboard')

        # Fallback a formulario tradicional SmartOrderForm
        form = SmartOrderForm(request.POST)
        if form.is_valid():
            order = form.save(commit=False)
            smart_name = form.cleaned_data['smart_product_name']
            
            # Buscar si el nombre coincide con un producto
            product = Product.objects.filter(title__iexact=smart_name).first()
            if product:
                order.product = product
                order.description = product.title
            else:
                order.product = None
                order.description = smart_name
                
            order.deposit_amount = deposit_val
            order.deposit_method = deposit_method_val
            order.final_payment_method = final_payment_method_val
            order.payment_notes = payment_notes_val
            order.has_vat = has_vat
            order.has_irpf = has_irpf
            if client_phone:
                order.client_phone = client_phone
            if client_email:
                order.client_email = client_email
            if client_contact:
                order.client_contact = client_contact
            order.include_shipping_in_total = include_shipping_in_total
            if uploaded_shipping_label:
                order.shipping_label = uploaded_shipping_label
            order.submission_token = submission_token
            try:
                with transaction.atomic():
                    order.save()
                    OrderItem.objects.create(
                        order=order,
                        product=order.product,
                        description=order.description,
                        quantity=order.quantity or 1,
                        weight_grams=order.weight_grams or 0.0,
                        print_time_hours=order.print_time_hours or 0.0,
                        print_time_minutes=order.print_time_minutes or 0,
                        extra_costs=order.extra_costs or 0.00,
                        unit_cost=order.unit_cost or 0.00,
                        total_cost=order.total_cost or 0.00,
                        unit_price=order.unit_price or 0.00,
                        price=order.price or 0.00,
                        status=order.status or 'Presupuestado',
                        notes=order.notes or ''
                    )
            except IntegrityError:
                if submission_token:
                    existing_order = Order.objects.select_related('branch').filter(submission_token=submission_token).first()
                    if existing_order:
                        if existing_order.branch:
                            request.session['crm_branch_slug'] = existing_order.branch.slug
                            request.session['branch_slug'] = existing_order.branch.slug
                            return redirect(f"{reverse('crm_dashboard')}?branch={existing_order.branch.slug}")
                        return redirect('crm_dashboard')
                raise
            if assigned_branch:
                request.session['crm_branch_slug'] = assigned_branch.slug
                request.session['branch_slug'] = assigned_branch.slug
                return redirect(f"{reverse('crm_dashboard')}?branch={assigned_branch.slug}")
            return redirect('crm_dashboard')
    else:
        form = SmartOrderForm()
    
    products_with_id = _serialize_catalog_products_lite()
    products = [p['title'] for p in products_with_id]
    
    # Filamentos activos para la sede activa (target_branch)
    branch_filaments = list(Filament.objects.filter(branch=target_branch, is_active=True).order_by('code'))
    filaments_json = json.dumps([{
        'id': f.id,
        'code': f.code,
        'brand': f.brand,
        'material': f.material,
        'color_name': f.color_name,
        'color_hex': f.color_hex,
        'display_name': f.display_name,
        'spools_closed': f.spools_closed,
        'spools_opened': f.spools_opened,
        'is_low_stock': f.is_low_stock
    } for f in branch_filaments])

    return render(request, 'order_form.html', {
        'form': form, 
        'submission_token': uuid.uuid4().hex,
        'products': products, 
        'products_with_id': products_with_id,
        'products_json': json.dumps(products_with_id, default=str),
        'payment_methods': [c[0] for c in Order.PAYMENT_METHOD_CHOICES],
        'correos_services': CORREOS_SERVICES,
        'customers': _filter_customers_by_branch(Customer.objects.all(), target_branch).order_by('-updated_at')[:50],
        'target_branch': target_branch,
        'branch_filaments': branch_filaments,
        'filaments_json': filaments_json,
    })

# =====================================================================
# VISTAS DEL CARRITO DE COMPRAS
# =====================================================================
import urllib.parse

def _get_or_create_cart(request):
    if not request.session.session_key:
        request.session.create()
    session_key = request.session.session_key
    cart, created = Cart.objects.get_or_create(session_key=session_key)
    return cart

def cart_view(request):
    """Muestra el carrito y genera el enlace a WhatsApp con el pedido completo."""
    cart = _get_or_create_cart(request)
    items = cart.items.all().order_by('id')
    
    # Sede activa para canalizar el pedido
    branch_slug = request.session.get('branch_slug')
    current_branch = None
    if branch_slug:
        current_branch = Branch.objects.filter(slug=branch_slug, is_active=True).first()
    if not current_branch:
        current_branch = Branch.objects.filter(is_main=True, is_active=True).first()
    
    greeting = current_branch.greeting_name if current_branch else "ProPrint3D"
    whatsapp_num = current_branch.whatsapp if current_branch else "34621042622"

    # Construir mensaje de WhatsApp
    if items.exists():
        message_lines = [f"Hola {greeting}, quiero realizar el siguiente pedido:"]
        for item in items:
            absolute_url = request.build_absolute_uri(reverse('product_detail', args=[item.product.slug]))
            message_lines.append(f"- {item.quantity}x {item.product.title} ({item.unit_price}€/u) -> {absolute_url}")
        
        message_lines.append(f"\nTotal: {cart.total_price}€")
        wa_message = "\n".join(message_lines)
        wa_url = f"https://wa.me/{whatsapp_num}?text={urllib.parse.quote(wa_message)}"
    else:
        wa_url = "#"
        
    context = {
        'cart': cart,
        'items': items,
        'wa_url': wa_url,
    }
    return render(request, 'cart.html', context)

def add_to_cart_view(request, product_id):
    """Añade un producto al carrito (soporta peticiones normales y AJAX)."""
    if request.method == 'POST':
        cart = _get_or_create_cart(request)
        if request.user.is_staff:
            product = get_object_or_404(Product, id=product_id)
        else:
            product = get_object_or_404(
                Product.objects.exclude(categories__is_private=True).distinct(),
                id=product_id,
                is_active=True,
            )
        
        # Verificar si ya está en el carrito
        cart_item, created = CartItem.objects.get_or_create(cart=cart, product=product)
        if not created:
            cart_item.quantity += 1
            cart_item.save()

        is_ajax = (
            request.headers.get('x-requested-with') == 'XMLHttpRequest' or
            request.headers.get('accept') == 'application/json' or
            request.POST.get('ajax') == '1'
        )
        if is_ajax:
            total_items = sum(item.quantity for item in cart.items.all())
            unit_price = float(product.sale_price if (product.is_on_sale and product.sale_price) else product.price)
            cart_total = float(cart.total_price)
            return JsonResponse({
                'success': True,
                'cart_item_count': total_items,
                'cart_total': f"{cart_total:.2f}",
                'product': {
                    'id': product.id,
                    'title': product.title,
                    'price': f"{unit_price:.2f}",
                    'image_url': product.main_image.url if product.main_image else None,
                    'quantity': cart_item.quantity,
                    'item_total': f"{float(cart_item.total_price):.2f}",
                }
            })
            
        return redirect(request.META.get('HTTP_REFERER', 'catalog'))
    return redirect('catalog')

def remove_from_cart_view(request, item_id):
    """Elimina un producto del carrito."""
    if request.method == 'POST':
        cart = _get_or_create_cart(request)
        item = get_object_or_404(CartItem, id=item_id, cart=cart)
        item.delete()
    return redirect('cart')

def update_cart_view(request, item_id):
    """Actualiza la cantidad de un producto."""
    if request.method == 'POST':
        cart = _get_or_create_cart(request)
        item = get_object_or_404(CartItem, id=item_id, cart=cart)
        action = request.POST.get('action')
        
        if action == 'increase':
            item.quantity += 1
            item.save()
        elif action == 'decrease':
            if item.quantity > 1:
                item.quantity -= 1
                item.save()
            else:
                item.delete()
    return redirect('cart')

# =====================================================================
# VISTA: download_product_model_file
# Propósito: Descarga segura de archivos 3D (.stl, .3mf) para administradores.
# =====================================================================
@staff_member_required
def download_product_model_file(request, slug):
    """
    Permite descargar el archivo STL/3MF adjunto a un producto.
    Acceso restringido exclusivamente a administradores y staff.
    """
    from django.http import FileResponse, Http404
    product = get_object_or_404(Product, slug=slug)
    if not product.model_file:
        raise Http404("Este producto no dispone de archivo 3D adjunto.")
    
    return FileResponse(
        product.model_file.open('rb'),
        as_attachment=True,
        filename=product.model_file_name
    )


@staff_member_required
def download_product_extra_file(request, slug, file_id):
    """Descarga un archivo adjunto (3MF, STL, tipografía, etc.) de un producto."""
    from django.http import Http404
    product = get_object_or_404(Product, slug=slug)
    pfile = get_object_or_404(ProductFile, id=file_id, product=product)
    if not pfile.file:
        raise Http404("Archivo no encontrado.")
    return FileResponse(
        pfile.file.open('rb'),
        as_attachment=True,
        filename=pfile.file_name or 'archivo'
    )


@staff_member_required
@require_POST
def product_file_delete_api(request, file_id):
    """Elimina un archivo adjunto individual de un producto."""
    pfile = get_object_or_404(ProductFile, id=file_id)
    fname = pfile.file.name if pfile.file else ''
    prod = pfile.product
    if pfile.file:
        pfile.file.delete(save=False)
    pfile.delete()
    if prod.model_file and prod.model_file.name == fname:
        prod.model_file = None
        prod.save(update_fields=['model_file'])
    return JsonResponse({'success': True})


@staff_member_required
def order_shipping_label_view(request, order_id):
    """Sirve la etiqueta de envío adjunta (Wallapop, Vinted, etc.) solo a administradores."""
    import mimetypes
    from django.http import Http404
    order = get_object_or_404(Order, id=order_id)
    if not order.shipping_label:
        raise Http404("Este pedido no tiene etiqueta de envío adjunta.")
    content_type, _ = mimetypes.guess_type(order.shipping_label.name)
    as_att = request.GET.get('download') == '1'
    return FileResponse(
        order.shipping_label.open('rb'),
        as_attachment=as_att,
        filename=order.shipping_label_name or f'etiqueta_pedido_{order.id}',
        content_type=content_type or 'application/octet-stream',
    )


@staff_member_required
@require_POST
def api_order_shipping_label(request, order_id):
    """Sube, reemplaza o elimina la etiqueta de envío de Wallapop/Vinted de un pedido."""
    order = get_object_or_404(Order, id=order_id)
    action = (request.POST.get('action') or '').strip().lower()

    if action == 'delete':
        if order.shipping_label:
            order.shipping_label.delete(save=False)
            order.shipping_label = None
            order.save(update_fields=['shipping_label'])
        return JsonResponse({'success': True, 'shipping_label_url': '', 'shipping_label_name': '', 'is_pdf': False})

    uploaded = request.FILES.get('shipping_label')
    if not uploaded:
        return JsonResponse({'success': False, 'error': 'No se recibió ningún archivo de etiqueta.'}, status=400)

    if order.shipping_label:
        order.shipping_label.delete(save=False)
    order.shipping_label = uploaded
    order.save(update_fields=['shipping_label'])

    return JsonResponse({
        'success': True,
        'shipping_label_url': reverse('order_shipping_label', args=[order.id]),
        'shipping_label_name': order.shipping_label_name,
        'is_pdf': (order.shipping_label_extension == 'pdf'),
    })


# =====================================================================
# VISTAS: Logística Correos & Clientes Frecuentes
# =====================================================================

@staff_member_required
def order_thermal_label_view(request, order_id):
    """
    Renderiza la vista optimizada para imprimir etiqueta de envío en rollo continuo
    térmico de 58 mm.
    - Remitente oficial fijo con QR de proprint3d.shop
    - Destinatario sin teléfono ni email (privacidad y petición expresa)
    - Al final: datos de control interno (Pedido, peso estimado, servicio) separados
      por línea de corte discontinua para recortar antes de adherir.
    """
    order = get_object_or_404(Order.objects.select_related('branch', 'customer'), id=order_id)
    order_items = list(order.items.select_related('product').prefetch_related('filaments').all())

    # Peso estimado: Suma dinámica de piezas + 100g tara (o peso manual si se configuró)
    weight_g = order.total_shipping_weight_grams
    if (not weight_g or weight_g <= 100) and order.shipping_package_weight and order.shipping_package_weight > 100:
        weight_g = order.shipping_package_weight
        
    service_names = dict(CORREOS_SERVICES)
    service_display = service_names.get(order.correos_service, order.correos_service or 'Carta Certificada')

    # Remitente dinámico según sede (fallback oficial)
    branch = order.branch
    if branch and branch.address:
        sender_name = branch.greeting_name or "ProPrint3D"
        sender_address = branch.address
        sender_city = branch.city or ""
    else:
        sender_name = "Eleazar Hernández · ProPrint3D"
        sender_address = "C/ Empordá 136"
        sender_city = "08186 Lliçà d'Amunt (Barcelona)"

    # Datos destinatario limpios
    dest_name = order.client_name
    dest_address = order.shipping_address or (order.customer.address if order.customer else '')
    dest_cp = order.shipping_postal_code or (order.customer.postal_code if order.customer else '')
    dest_city = order.shipping_city or (order.customer.city if order.customer else '')
    dest_province = order.shipping_province or (order.customer.province if order.customer else '')
    
    # Si no tiene desglose de dirección pero tiene texto en client_contact o shipping, proveer respaldo legible
    if not dest_address and order.shipping and order.shipping.lower() not in ['correos', 'envío', 'envio', 'vinted go', 'inpost', 'gls', 'en mano']:
        dest_address = order.shipping

    from .utils.catalog_pdf import generate_qr_base64
    qr_base64 = generate_qr_base64('https://proprint3d.shop/')

    has_shipping_label = bool(order.shipping_label)
    shipping_label_is_image = bool(order.shipping_label and order.shipping_label_extension != 'pdf')
    shipping_label_url = reverse('order_shipping_label', args=[order.id]) if has_shipping_label else ''

    context = {
        'order': order,
        'order_items': order_items,
        'sender_name': sender_name,
        'sender_address': sender_address,
        'sender_city': sender_city,
        'dest_name': dest_name,
        'dest_address': dest_address,
        'dest_postal_code': dest_cp,
        'dest_city': dest_city,
        'dest_province': dest_province,
        'has_complete_address': bool(dest_address and dest_cp and dest_city),
        'correos_service_name': service_display,
        'estimated_weight_g': round(weight_g),
        'autoprint': request.GET.get('autoprint') == '1',
        'qr_base64': qr_base64,
        'has_shipping_label': has_shipping_label,
        'shipping_label_is_image': shipping_label_is_image,
        'shipping_label_url': shipping_label_url,
        'shipping_method_badge': order.shipping or ('Correos' if order.correos_tracking_number else 'Envío propio'),
        'is_hand_delivery': (order.shipping or '').strip().lower() == 'en mano',
        'hand_delivery_display': order.hand_delivery_datetime.strftime('%d/%m/%Y · %H:%M') if order.hand_delivery_datetime else '',
    }
    return render(request, 'shipping_thermal_label.html', context)


@staff_member_required
def api_customers_search(request):
    """
    API JSON para autocompletado y búsqueda en tiempo real de clientes habituales.
    Filtra por la sede activa para mantener listas separadas entre sedes.
    Permite buscar por nombre, teléfono (flexible ignorando formato/espacios), email,
    ciudad, código postal o dirección.
    """
    import re
    q = request.GET.get('q', '').strip()
    selected_branch = _resolve_crm_branch(
        request,
        explicit_slug=(request.GET.get('branch') or '').strip().lower() or None,
        explicit_id=request.GET.get('branch_id'),
        allow_all=True,
    )
    customers_qs = _filter_customers_by_branch(Customer.objects.select_related('branch'), selected_branch)
    if q:
        digits = re.sub(r'\D', '', q)
        q_filter = (
            Q(name__icontains=q) |
            Q(phone__icontains=q) |
            Q(email__icontains=q) |
            Q(city__icontains=q) |
            Q(postal_code__icontains=q) |
            Q(address__icontains=q)
        )
        if len(digits) >= 3:
            # Buscar clientes cuyo teléfono contenga los dígitos buscados sin importar espacios ni caracteres
            all_recent = list(customers_qs.order_by('-updated_at')[:300])
            phone_matched_ids = [
                c.id for c in all_recent
                if c.phone and digits in re.sub(r'\D', '', c.phone)
            ]
            if phone_matched_ids:
                customers_qs = customers_qs.filter(Q(id__in=phone_matched_ids) | q_filter)
            else:
                customers_qs = customers_qs.filter(q_filter)
        else:
            customers_qs = customers_qs.filter(q_filter)
    
    customers_qs = customers_qs.order_by('-updated_at')[:25]
    
    results = []
    for c in customers_qs:
        results.append({
            'id': c.id,
            'name': c.name,
            'phone': c.phone or '',
            'email': c.email or '',
            'address': c.address or '',
            'postal_code': c.postal_code or '',
            'city': c.city or '',
            'province': c.province or '',
            'notes': c.notes or '',
            'full_address': c.full_address,
            'branch_slug': c.branch.slug if c.branch else '',
            'branch_name': c.branch.name if c.branch else '',
            'order_count': c.total_orders,
            'total_spent': float(c.total_spent or 0.0),
        })
        
    return JsonResponse({'success': True, 'customers': results})


@staff_member_required
def api_customer_save(request):
    """
    API JSON para crear o actualizar un cliente habitual en su sede correspondiente.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido.'}, status=405)
        
    try:
        data = json.loads(request.body)
        cust_id = data.get('id')
        name = data.get('name', '').strip()
        if not name:
            return JsonResponse({'success': False, 'error': 'El nombre del cliente es obligatorio.'}, status=400)

        target_branch = _resolve_crm_branch(
            request,
            explicit_slug=(data.get('branch_slug') or data.get('branch') or '').strip().lower() or None,
            explicit_id=data.get('branch_id'),
            allow_all=False,
        )
            
        if cust_id:
            customer = get_object_or_404(Customer, id=cust_id)
            if not request.user.is_superuser and not _customer_matches_branch(customer, target_branch):
                return JsonResponse({'success': False, 'error': 'No tienes permisos para modificar clientes de otra sede.'}, status=403)
            if not customer.branch and target_branch:
                customer.branch = target_branch
        else:
            customer = Customer(branch=target_branch)
            
        customer.name = name
        customer.phone = re.sub(r'\s+', '', str(data.get('phone') or ''))
        customer.email = data.get('email', '').strip()
        customer.address = data.get('address', '').strip()
        customer.postal_code = data.get('postal_code', '').strip()
        customer.city = data.get('city', '').strip()
        customer.province = data.get('province', '').strip()
        customer.notes = data.get('notes', '').strip()
        customer.save()
        
        return JsonResponse({
            'success': True,
            'customer': {
                'id': customer.id,
                'name': customer.name,
                'phone': customer.phone,
                'email': customer.email,
                'address': customer.address,
                'postal_code': customer.postal_code,
                'city': customer.city,
                'province': customer.province,
                'notes': customer.notes,
                'full_address': customer.full_address,
                'branch_slug': customer.branch.slug if customer.branch else '',
                'branch_name': customer.branch.name if customer.branch else '',
            }
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@staff_member_required
def api_update_order_platform(request, order_id):
    """
    API rápida para actualizar la plataforma de venta de un pedido desde el Kanban.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido.'}, status=405)

    try:
        data = json.loads(request.body)
        order = get_object_or_404(Order, id=order_id)
        platform_val = str(data.get('platform') or '').strip()
        if platform_val == 'Directo':
            platform_val = 'WhatsApp'
        valid_platforms = dict(Order.PLATFORM_CHOICES)
        if platform_val and platform_val not in valid_platforms:
            return JsonResponse({'success': False, 'error': 'Plataforma no válida.'}, status=400)

        order.platform = platform_val
        order.save(update_fields=['platform'])

        return JsonResponse({
            'success': True,
            'order_id': order.id,
            'platform': order.platform or '',
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@staff_member_required
def api_calculate_shipping_rates(request):
    """
    API JSON para cotizar tarifas oficiales de Correos España 2026 en tiempo real.
    Acepta peso real de las piezas en gramos y aplica la tara de 100g de embalaje una sola vez.
    """
    weight_grams = float(request.GET.get('weight_grams') or request.POST.get('weight_grams') or 0.0)
    add_tare = request.GET.get('add_tare', '1') in ['1', 'true', True]
    packaging_margin = PACKAGING_TARE_DEFAULT_GRAMS if add_tare else 0

    length = request.GET.get('length') or request.POST.get('length')
    width = request.GET.get('width') or request.POST.get('width')
    height = request.GET.get('height') or request.POST.get('height')
    destination = request.GET.get('destination', 'peninsula')

    length_cm = float(length) if length else None
    width_cm = float(width) if width else None
    height_cm = float(height) if height else None

    analysis = calculate_all_correos_options(
        weight_grams=weight_grams,
        packaging_margin_grams=packaging_margin,
        length_cm=length_cm,
        width_cm=width_cm,
        height_cm=height_cm,
        destination=destination
    )
    
    return JsonResponse({'success': True, 'shipping_analysis': analysis})


@staff_member_required
def api_update_order_hand_delivery(request, order_id):
    """Guarda la fecha/hora prevista de entrega en mano y la sincroniza con Google Calendar por sede."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido.'}, status=405)
    try:
        data = json.loads(request.body or '{}')
        order = get_object_or_404(Order, id=order_id)
        if not request.user.is_superuser and hasattr(request.user, 'profile') and request.user.profile.branch:
            if order.branch and order.branch != request.user.profile.branch:
                return JsonResponse({'success': False, 'error': 'No tienes permisos para modificar este pedido de otra sede.'}, status=403)

        raw_dt = (data.get('hand_delivery_datetime') or '').strip()
        if raw_dt:
            parsed_dt = None
            for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S'):
                try:
                    parsed_dt = datetime.datetime.strptime(raw_dt, fmt)
                    break
                except ValueError:
                    continue
            if not parsed_dt:
                return JsonResponse({'success': False, 'error': 'Formato de fecha y hora inválido.'}, status=400)
            order.hand_delivery_datetime = parsed_dt
        else:
            order.hand_delivery_datetime = None

        order.save(update_fields=['hand_delivery_datetime'])

        from .utils.google_calendar import sync_order_hand_delivery_event
        cal_res = sync_order_hand_delivery_event(order)

        return JsonResponse({
            'success': True,
            'order_id': order.id,
            'hand_delivery_datetime': order.hand_delivery_datetime.strftime('%Y-%m-%dT%H:%M') if order.hand_delivery_datetime else '',
            'hand_delivery_display': order.hand_delivery_datetime.strftime('%d/%m/%Y %H:%M') if order.hand_delivery_datetime else '',
            'calendar': cal_res,
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@staff_member_required
def api_update_order_shipping(request, order_id):
    """
    API rápida para actualizar datos logísticos y número de seguimiento de un pedido
    directamente desde la tarjeta del CRM o desde la vista móvil.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido.'}, status=405)
        
    try:
        data = json.loads(request.body)
        order = get_object_or_404(Order, id=order_id)
        
        if 'shipping' in data and data['shipping'] is not None:
            order.shipping = str(data['shipping']).strip()

        if 'correos_tracking_number' in data:
            order.correos_tracking_number = data['correos_tracking_number'].strip() if data['correos_tracking_number'] else ''
            
        if 'correos_service' in data and data['correos_service']:
            order.correos_service = data['correos_service'].strip()
            
        if 'shipping_cost_estimated' in data:
            try:
                order.shipping_cost_estimated = decimal.Decimal(str(data['shipping_cost_estimated']).replace(',', '.'))
            except Exception:
                pass

        if 'shipping_cost_paid_by' in data:
            order.shipping_cost_paid_by = data['shipping_cost_paid_by']
            
        if 'shipping_address' in data:
            order.shipping_address = data['shipping_address'].strip()
        if 'shipping_postal_code' in data:
            order.shipping_postal_code = data['shipping_postal_code'].strip()
        if 'shipping_city' in data:
            order.shipping_city = data['shipping_city'].strip()
        if 'shipping_province' in data:
            order.shipping_province = data['shipping_province'].strip()

        # Si se solicita avanzar estado a 'Enviado' automáticamente al registrar tracking
        if data.get('mark_as_shipped') and order.status != 'Enviado':
            order.status = 'Enviado'
            order.update_status_dates('Enviado')
            # También actualizar piezas a Enviado si procede
            order.items.exclude(status__in=['Enviado', 'Entregado', 'Cobrado']).update(status='Enviado')

        order.save()
        
        return JsonResponse({
            'success': True,
            'order_id': order.id,
            'shipping': order.shipping or '',
            'correos_service': order.correos_service,
            'correos_tracking_number': order.correos_tracking_number,
            'correos_tracking_url': order.correos_tracking_url,
            'tracking_carrier': order.tracking_carrier,
            'tracking_carrier_label': order.tracking_carrier_label,
            'status': order.status,
            'formatted_shipping_address': order.formatted_shipping_address,
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@staff_member_required
def api_update_order_platform(request, order_id):
    """
    API rápida para actualizar la plataforma de venta de un pedido desde el Kanban.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Método no permitido.'}, status=405)

    try:
        data = json.loads(request.body)
        order = get_object_or_404(Order, id=order_id)
        platform_val = str(data.get('platform') or '').strip()
        if platform_val == 'Directo':
            platform_val = 'WhatsApp'
        valid_platforms = dict(Order.PLATFORM_CHOICES)
        if platform_val and platform_val not in valid_platforms:
            return JsonResponse({'success': False, 'error': 'Plataforma no válida.'}, status=400)

        order.platform = platform_val
        order.save(update_fields=['platform'])

        return JsonResponse({
            'success': True,
            'order_id': order.id,
            'platform': order.platform or '',
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


SPANISH_PROVINCES = {
    '01': 'Álava / Araba', '02': 'Albacete', '03': 'Alicante / Alacant', '04': 'Almería',
    '05': 'Ávila', '06': 'Badajoz', '07': 'Illes Balears', '08': 'Barcelona', '09': 'Burgos',
    '10': 'Cáceres', '11': 'Cádiz', '12': 'Castellón / Castelló', '13': 'Ciudad Real',
    '14': 'Córdoba', '15': 'A Coruña', '16': 'Cuenca', '17': 'Girona', '18': 'Granada',
    '19': 'Guadalajara', '20': 'Gipuzkoa', '21': 'Huelva', '22': 'Huesca', '23': 'Jaén',
    '24': 'León', '25': 'Lleida', '26': 'La Rioja', '27': 'Lugo', '28': 'Madrid',
    '29': 'Málaga', '30': 'Murcia', '31': 'Navarra', '32': 'Ourense', '33': 'Asturias',
    '34': 'Palencia', '35': 'Las Palmas', '36': 'Pontevedra', '37': 'Salamanca',
    '38': 'Santa Cruz de Tenerife', '39': 'Cantabria', '40': 'Segovia', '41': 'Sevilla',
    '42': 'Soria', '43': 'Tarragona', '44': 'Teruel', '45': 'Toledo', '46': 'Valencia / València',
    '47': 'Valladolid', '48': 'Bizkaia', '49': 'Zamora', '50': 'Zaragoza', '51': 'Ceuta', '52': 'Melilla'
}

@staff_member_required
def api_postal_code_lookup(request, cp):
    """
    Autocompleta provincia y localidad a partir del código postal español.
    """
    cp_clean = str(cp).strip().zfill(5)
    prefix = cp_clean[:2]
    province = SPANISH_PROVINCES.get(prefix, '')
    city = ''

    # 1. Buscar primero en la base de datos local (clientes o pedidos anteriores)
    cust_match = Customer.objects.filter(postal_code=cp_clean).exclude(city='').first()
    if cust_match and cust_match.city:
        city = cust_match.city
    else:
        order_match = Order.objects.filter(shipping_postal_code=cp_clean).exclude(shipping_city='').first()
        if order_match and order_match.shipping_city:
            city = order_match.shipping_city

    # 2. Si no está en BD, consultar zippopotam.us
    if not city:
        import urllib.request
        import json
        try:
            url = f"https://api.zippopotam.us/es/{cp_clean}"
            req = urllib.request.Request(url, headers={'User-Agent': 'ProPrint3D/1.0'})
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode('utf-8'))
                    places = data.get('places', [])
                    if places:
                        city = places[0].get('place name', '')
        except Exception:
            pass

    return JsonResponse({
        'success': True,
        'postal_code': cp_clean,
        'province': province,
        'city': city
    })


def switch_branch_view(request, branch_slug):
    """
    Permite al usuario cambiar entre España y Canarias guardando la elección en la sesión.
    Redirige de vuelta a la página donde estaba el visitante.
    """
    slug_clean = branch_slug.strip().lower()
    if Branch.objects.filter(slug=slug_clean, is_active=True).exists():
        request.session['branch_slug'] = slug_clean
        
    next_url = request.META.get('HTTP_REFERER') or '/'
    # Evitar redirecciones infinitas o no deseadas
    if '/cambiar-sede/' in next_url:
        next_url = '/'
    return redirect(next_url)


# =====================================================================
# VISTAS: Inventario de Filamentos (Spoolman nativo)
# =====================================================================

@staff_member_required
def filament_inventory_view(request):
    """
    Vista principal de gestión de inventario de filamentos y bobinas por sede.
    Muestra métricas de bobinas cerradas/abiertas, estado de alertas y listado.
    """
    user_branch = None
    if hasattr(request.user, 'profile') and request.user.profile.branch:
        user_branch = request.user.profile.branch

    is_superuser = request.user.is_superuser
    crm_branches = cache.get_or_set(
        'proprint3d:all_branches',
        lambda: list(Branch.objects.filter(is_active=True).order_by('-is_main', 'name')),
        300,
    )

    if is_superuser:
        selected_branch_slug = request.GET.get('branch', 'espana').strip().lower()
        selected_branch = Branch.objects.filter(slug=selected_branch_slug, is_active=True).first()
        if not selected_branch:
            selected_branch = Branch.objects.filter(is_main=True, is_active=True).first() or Branch.objects.first()
            selected_branch_slug = selected_branch.slug if selected_branch else 'espana'
    else:
        selected_branch = user_branch or Branch.objects.filter(is_main=True, is_active=True).first() or Branch.objects.first()
        selected_branch_slug = selected_branch.slug if selected_branch else 'espana'

    filaments_qs = Filament.objects.filter(branch=selected_branch)

    # Búsqueda
    q = request.GET.get('q', '').strip()
    if q:
        if q.isdigit():
            filaments_qs = filaments_qs.filter(code=int(q))
        else:
            filaments_qs = filaments_qs.filter(
                Q(brand__icontains=q) |
                Q(material__icontains=q) |
                Q(color_name__icontains=q) |
                Q(notes__icontains=q)
            )

    # Filtro por material
    material_filter = request.GET.get('material', '').strip()
    if material_filter:
        filaments_qs = filaments_qs.filter(material__iexact=material_filter)

    # Filtro por alerta
    alert_filter = request.GET.get('alert', '').strip()
    if alert_filter == 'low':
        filaments_qs = [f for f in filaments_qs if f.is_low_stock]

    # Lista final ordenada
    filaments = list(filaments_qs.order_by('code')) if not isinstance(filaments_qs, list) else sorted(filaments_qs, key=lambda f: f.code)

    # Métricas agregadas
    all_branch_filaments = list(Filament.objects.filter(branch=selected_branch))
    total_filaments = len(all_branch_filaments)
    total_closed = sum(f.spools_closed for f in all_branch_filaments)
    total_opened = sum(f.spools_opened for f in all_branch_filaments)
    low_stock_count = sum(1 for f in all_branch_filaments if f.is_low_stock)

    # Próximo número recomendado
    max_code = Filament.objects.filter(branch=selected_branch).aggregate(Max('code'))['code__max'] or 0
    next_code = max_code + 1

    # Materiales únicos disponibles para el filtro
    available_materials = list(Filament.objects.filter(branch=selected_branch).values_list('material', flat=True).distinct().order_by('material'))

    return render(request, 'filament_inventory.html', {
        'selected_branch': selected_branch,
        'selected_branch_slug': selected_branch_slug,
        'crm_branches': crm_branches,
        'is_superuser': is_superuser,
        'filaments': filaments,
        'total_filaments': total_filaments,
        'total_closed': total_closed,
        'total_opened': total_opened,
        'low_stock_count': low_stock_count,
        'next_code': next_code,
        'available_materials': available_materials,
        'search_query': q,
        'material_filter': material_filter,
        'alert_filter': alert_filter,
    })


@staff_member_required
@require_POST
def api_filament_adjust_stock(request):
    """
    Ajusta rápidamente el stock de bobinas de un filamento (+, -, abrir bobina).
    """
    try:
        data = json.loads(request.body)
        filament_id = data.get('filament_id')
        action = data.get('action') # 'open_spool', 'inc_closed', 'dec_closed', 'inc_opened', 'dec_opened'
        
        filament = get_object_or_404(Filament, id=filament_id)
        
        if action == 'open_spool':
            if filament.spools_closed > 0:
                filament.spools_closed -= 1
                filament.spools_opened += 1
            else:
                return JsonResponse({'success': False, 'error': 'No quedan bobinas cerradas para abrir.'}, status=400)
        elif action == 'inc_closed':
            filament.spools_closed += 1
        elif action == 'dec_closed':
            filament.spools_closed = max(0, filament.spools_closed - 1)
        elif action == 'inc_opened':
            filament.spools_opened += 1
        elif action == 'dec_opened':
            filament.spools_opened = max(0, filament.spools_opened - 1)
        else:
            return JsonResponse({'success': False, 'error': 'Acción no válida'}, status=400)

        filament.save()
        return JsonResponse({
            'success': True,
            'spools_closed': filament.spools_closed,
            'spools_opened': filament.spools_opened,
            'is_low_stock': filament.is_low_stock,
            'min_closed_alert': filament.min_closed_alert
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@staff_member_required
@require_POST
def api_filament_save(request):
    """
    Crea o actualiza un filamento vía AJAX.
    """
    try:
        data = json.loads(request.body)
        filament_id = data.get('id')
        branch_id = data.get('branch_id')
        code = int(data.get('code', 1))
        brand = data.get('brand', '').strip()
        material = data.get('material', 'PLA').strip()
        color_name = data.get('color_name', '').strip()
        color_hex = data.get('color_hex', '#808080').strip()
        spools_closed = int(data.get('spools_closed', 0))
        spools_opened = int(data.get('spools_opened', 1))
        min_closed_alert = int(data.get('min_closed_alert', 1))
        cost_per_kg = float(data.get('cost_per_kg', 20.00))
        notes = data.get('notes', '').strip()

        if not brand or not color_name:
            return JsonResponse({'success': False, 'error': 'La marca y el nombre del color son obligatorios.'}, status=400)

        branch = get_object_or_404(Branch, id=branch_id)

        # Si es nuevo filamento, verificar que el código no esté ocupado en esta sede
        if not filament_id:
            if Filament.objects.filter(branch=branch, code=code).exists():
                return JsonResponse({'success': False, 'error': f'El número #{code} ya está asignado a otro filamento en esta sede.'}, status=400)
            filament = Filament(branch=branch)
        else:
            filament = get_object_or_404(Filament, id=filament_id)
            if Filament.objects.filter(branch=branch, code=code).exclude(id=filament_id).exists():
                return JsonResponse({'success': False, 'error': f'El número #{code} ya está asignado a otro filamento en esta sede.'}, status=400)

        filament.branch = branch
        filament.code = code
        filament.brand = brand
        filament.material = material
        filament.color_name = color_name
        filament.color_hex = color_hex
        filament.spools_closed = max(0, spools_closed)
        filament.spools_opened = max(0, spools_opened)
        filament.min_closed_alert = max(0, min_closed_alert)
        filament.cost_per_kg = cost_per_kg
        filament.notes = notes
        filament.save()

        return JsonResponse({
            'success': True,
            'filament': {
                'id': filament.id,
                'code': filament.code,
                'brand': filament.brand,
                'material': filament.material,
                'color_name': filament.color_name,
                'color_hex': filament.color_hex,
                'spools_closed': filament.spools_closed,
                'spools_opened': filament.spools_opened,
                'min_closed_alert': filament.min_closed_alert,
                'is_low_stock': filament.is_low_stock,
                'display_name': filament.display_name
            }
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@staff_member_required
def api_filament_list(request):
    """
    Devuelve lista en JSON de filamentos activos para el autocompletado en pedidos.
    """
    branch_slug = request.GET.get('branch', '').strip().lower()
    branch_id = request.GET.get('branch_id')

    if branch_id:
        branch = Branch.objects.filter(id=branch_id, is_active=True).first()
    elif branch_slug:
        branch = Branch.objects.filter(slug=branch_slug, is_active=True).first()
    else:
        branch = Branch.objects.filter(is_main=True, is_active=True).first() or Branch.objects.first()

    if not branch:
        return JsonResponse({'success': True, 'filaments': []})

    filaments = Filament.objects.filter(branch=branch, is_active=True).order_by('code')
    data = [{
        'id': f.id,
        'code': f.code,
        'brand': f.brand,
        'material': f.material,
        'color_name': f.color_name,
        'color_hex': f.color_hex,
        'display_name': f.display_name,
        'spools_closed': f.spools_closed,
        'spools_opened': f.spools_opened,
        'is_low_stock': f.is_low_stock
    } for f in filaments]

    return JsonResponse({'success': True, 'filaments': data})


@staff_member_required
@require_POST
def api_filament_delete(request, filament_id):
    """
    Elimina un filamento.
    """
    filament = get_object_or_404(Filament, id=filament_id)
    filament.delete()
    return JsonResponse({'success': True})


def serve_private_media_view(request, file_path):
    """
    Sirve archivos de PRIVATE_MEDIA_ROOT exclusivamente a administradores autenticados.
    Devuelve 404 para cualquier usuario no-staff y evita caché en Cloudflare/navegadores.
    """
    if not (request.user.is_authenticated and request.user.is_staff):
        raise Http404("Archivo no encontrado.")

    import mimetypes

    private_root = os.path.abspath(str(settings.PRIVATE_MEDIA_ROOT))
    safe_rel = os.path.normpath(file_path).lstrip(os.sep).lstrip('/')
    full_path = os.path.abspath(os.path.join(private_root, safe_rel))

    if not full_path.startswith(private_root + os.sep) or not os.path.isfile(full_path):
        raise Http404("Archivo no encontrado.")

    content_type, _ = mimetypes.guess_type(full_path)
    response = FileResponse(open(full_path, 'rb'), content_type=content_type or 'application/octet-stream')
    response['Cache-Control'] = 'private, no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response



