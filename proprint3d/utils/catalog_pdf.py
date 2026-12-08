import os
import io
import sys
import gc
import json
import time
import shutil
import base64
import hashlib
import tempfile
import subprocess
import urllib.parse
import unicodedata
import re
import logging
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import qrcode
from PIL import Image
from django.conf import settings
from django.template.loader import render_to_string
import weasyprint

try:
    import fcntl
except ImportError:
    fcntl = None

logger = logging.getLogger(__name__)

MAX_CACHED_PDFS = 25
MAX_CACHED_THUMBS = 500
RUNNING_JOB_STALE_SECONDS = 300
_CACHE_KEY_RE = re.compile(r'^[0-9a-f]{32}$')


def is_valid_cache_key(cache_key):
    """Valida que la clave de caché sea un hash hexadecimal SHA-256 truncado seguro."""
    return bool(cache_key and _CACHE_KEY_RE.match(str(cache_key)))


def get_catalog_pdf_cache_dir():
    """Devuelve y asegura el directorio persistente de caché para catálogos PDF."""
    cache_dir = os.path.join(str(settings.MEDIA_ROOT), 'catalog_pdf_cache')
    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def get_catalog_thumbs_cache_dir():
    """Devuelve y asegura el directorio de miniaturas optimizadas en disco."""
    thumbs_dir = os.path.join(get_catalog_pdf_cache_dir(), 'thumbs')
    os.makedirs(thumbs_dir, exist_ok=True)
    return thumbs_dir


def _prune_directory(directory, suffix, max_files):
    """Elimina los archivos más antiguos cuando se supera el máximo permitido."""
    try:
        entries = []
        for entry in os.scandir(directory):
            if entry.is_file() and entry.name.endswith(suffix):
                entries.append((entry.stat().st_mtime, entry.path))
        if len(entries) <= max_files:
            return
        entries.sort(key=lambda item: item[0], reverse=True)
        for _, stale_path in entries[max_files:]:
            try:
                os.remove(stale_path)
                if suffix == '.pdf':
                    base = stale_path[:-4]
                    for sidecar in ('.meta.json', '.status.json', '.lock', '.job.json'):
                        sidecar_path = base + sidecar
                        if os.path.exists(sidecar_path):
                            os.remove(sidecar_path)
            except OSError:
                pass
    except OSError:
        pass


def _resolve_disk_image_path(file_path_or_field):
    """Resuelve la ruta absoluta en disco de una imagen (FieldFile o str)."""
    if not file_path_or_field:
        return None
    try:
        if hasattr(file_path_or_field, 'path') and getattr(file_path_or_field, 'name', None):
            path = file_path_or_field.path
            if path and os.path.exists(path):
                return path
        elif isinstance(file_path_or_field, (str, os.PathLike)):
            path = str(file_path_or_field)
            if os.path.exists(path):
                return path
    except Exception:
        return None
    return None


def generate_qr_base64(data_url):
    """Genera una imagen QR en formato data:image/png;base64 ultraligera y rápida."""
    try:
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=2,
            border=1,
        )
        qr.add_data(data_url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#0f172a", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("utf-8")
    except Exception as e:
        logger.warning(f"Error generando QR: {e}")
        return None


def get_optimized_image_uri(file_path_or_field, max_dim=300, quality=72):
    """
    Redimensiona una imagen una única vez y la guarda en caché persistente en disco,
    devolviendo su URI file:// para que WeasyPrint la lea sin inflar el HTML ni la RAM.
    """
    file_path = _resolve_disk_image_path(file_path_or_field)
    if not file_path:
        return None

    try:
        mtime = os.path.getmtime(file_path)
        sig = f"{file_path}|{mtime}|{max_dim}|{quality}".encode('utf-8')
        thumb_name = f"{hashlib.sha1(sig).hexdigest()}.jpg"
        thumbs_dir = get_catalog_thumbs_cache_dir()
        thumb_path = os.path.join(thumbs_dir, thumb_name)

        if not os.path.exists(thumb_path):
            with Image.open(file_path) as img:
                if img.mode in ('RGBA', 'LA', 'P'):
                    bg = Image.new('RGB', img.size, (255, 255, 255))
                    if img.mode == 'P':
                        img = img.convert('RGBA')
                    bg.paste(img, mask=img.split()[-1] if img.mode == 'RGBA' else None)
                    img = bg
                elif img.mode != 'RGB':
                    img = img.convert('RGB')

                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

                tmp_path = f"{thumb_path}.{os.getpid()}.tmp"
                img.save(tmp_path, format="JPEG", quality=quality, optimize=True)
                os.replace(tmp_path, thumb_path)

            _prune_directory(thumbs_dir, '.jpg', MAX_CACHED_THUMBS)

        return Path(thumb_path).resolve().as_uri()
    except Exception as e:
        logger.warning(f"Error optimizando imagen para PDF ({file_path_or_field}): {e}")
        return None


def get_optimized_image_base64(file_path_or_field, max_dim=400, quality=80):
    """Mantiene compatibilidad devolviendo data:image/jpeg;base64 desde la miniatura en disco."""
    uri = get_optimized_image_uri(file_path_or_field, max_dim=max_dim, quality=quality)
    if not uri:
        return None
    try:
        parsed = urllib.parse.urlparse(uri)
        local_path = urllib.parse.unquote(parsed.path)
        with open(local_path, 'rb') as f:
            return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode('utf-8')
    except Exception:
        return None


def sanitize_filename(name):
    normalized = unicodedata.normalize('NFKD', str(name or '')).encode('ASCII', 'ignore').decode('utf-8')
    clean = re.sub(r'[^\w\-]', '_', normalized).strip('_')
    return re.sub(r'_+', '_', clean) or "Catalogo"


def _normalize_slug_list(category_slug=None, category_slugs=None):
    """Normaliza la lista de slugs de categoría seleccionados."""
    slug_list = []
    if category_slugs:
        if isinstance(category_slugs, str):
            slug_list = [s.strip() for s in category_slugs.split(',') if s.strip()]
        else:
            slug_list = [str(s).strip() for s in category_slugs if str(s).strip()]
    elif category_slug:
        slug_list = [s.strip() for s in str(category_slug).split(',') if s.strip()]

    return sorted({s for s in slug_list if s.lower() not in ('todas', 'todos', 'all', '')})


def _compute_catalog_data_fingerprint(branch=None):
    """
    Calcula en ~1-2ms un hash determinista del estado actual del catálogo en BD
    (productos activos, categorías, relaciones y sede), invalidando la caché solo cuando algo cambia.
    """
    from proprint3d.models import Product, Category

    hasher = hashlib.sha256()

    for row in Product.objects.filter(is_active=True).order_by('id').values_list(
        'id', 'title', 'price', 'sale_price', 'is_on_sale', 'is_pack',
        'dimensions', 'description', 'main_image'
    ):
        hasher.update(repr(row).encode('utf-8'))

    for row in Category.objects.order_by('id').values_list('id', 'name', 'slug', 'description'):
        hasher.update(repr(row).encode('utf-8'))

    m2m_model = Product.categories.through
    for row in m2m_model.objects.order_by('product_id', 'category_id').values_list('product_id', 'category_id'):
        hasher.update(repr(row).encode('utf-8'))

    if branch:
        branch_tuple = (
            branch.slug,
            branch.whatsapp,
            branch.phone,
            branch.greeting_name,
            branch.address,
            branch.city,
        )
        hasher.update(repr(branch_tuple).encode('utf-8'))
    else:
        hasher.update(b'no-branch')

    return hasher.hexdigest()


def compute_catalog_cache_key(
    category_slug=None,
    category_slugs=None,
    include_prices=True,
    include_descriptions=False,
    custom_title=None,
    custom_subtitle=None,
    custom_slogan=None,
    custom_description=None,
    branch=None,
):
    """Genera una clave SHA-256 determinista compartible entre todos los workers y reinicios."""
    normalized_slugs = _normalize_slug_list(category_slug=category_slug, category_slugs=category_slugs)
    payload = {
        'v': 2,
        'slugs': normalized_slugs,
        'include_prices': bool(include_prices),
        'include_descriptions': bool(include_descriptions),
        'custom_title': (custom_title or '').strip(),
        'custom_subtitle': (custom_subtitle or '').strip(),
        'custom_slogan': (custom_slogan or '').strip(),
        'custom_description': (custom_description or '').strip(),
        'branch_slug': branch.slug if branch else 'default',
        'data_fp': _compute_catalog_data_fingerprint(branch=branch),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:32]


def _cache_paths(cache_key):
    cache_dir = get_catalog_pdf_cache_dir()
    base = os.path.join(cache_dir, cache_key)
    return {
        'pdf': f"{base}.pdf",
        'meta': f"{base}.meta.json",
        'status': f"{base}.status.json",
        'lock': f"{base}.lock",
        'job': f"{base}.job.json",
    }


def _read_json_file(path):
    try:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        return None
    return None


def _write_json_file_atomic(path, data):
    tmp_path = f"{path}.{os.getpid()}.tmp"
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp_path, path)


def get_cached_catalog_pdf(cache_key):
    """Devuelve metadatos y ruta en disco si el PDF ya existe en caché, o None."""
    if not is_valid_cache_key(cache_key):
        return None
    paths = _cache_paths(cache_key)
    if not os.path.exists(paths['pdf']) or os.path.getsize(paths['pdf']) == 0:
        return None
    meta = _read_json_file(paths['meta']) or {}
    filename = meta.get('filename') or f"Catalogo_ProPrint3D_{datetime.now().strftime('%Y%m%d')}.pdf"
    return {
        'cache_key': cache_key,
        'pdf_path': paths['pdf'],
        'filename': filename,
        'total_products': meta.get('total_products', 0),
        'size_bytes': meta.get('size_bytes', os.path.getsize(paths['pdf'])),
        'created_at': meta.get('created_at'),
    }


def get_catalog_pdf_job_status(cache_key):
    """Consulta el estado actual de generación en caché/disco para una clave dada."""
    if not is_valid_cache_key(cache_key):
        return {'status': 'invalid', 'error': 'Clave de catálogo no válida.'}

    cached = get_cached_catalog_pdf(cache_key)
    if cached:
        return {
            'status': 'ready',
            'cache_key': cache_key,
            'filename': cached['filename'],
            'size_bytes': cached['size_bytes'],
            'total_products': cached['total_products'],
            'progress': 100,
            'step': '¡Catálogo listo!',
        }

    paths = _cache_paths(cache_key)
    status_data = _read_json_file(paths['status'])
    if not status_data:
        return {'status': 'missing', 'cache_key': cache_key}

    state = status_data.get('status')
    if state in ('pending', 'running'):
        started_at = status_data.get('started_at', 0)
        pid = status_data.get('pid')
        if time.time() - started_at > RUNNING_JOB_STALE_SECONDS:
            return {'status': 'error', 'cache_key': cache_key, 'error': 'La generación superó el tiempo máximo esperado. Inténtalo de nuevo.'}
        if state == 'running' and pid:
            try:
                os.kill(int(pid), 0)
            except OSError:
                # Si el subproceso terminó de forma inesperada sin escribir el PDF
                if not get_cached_catalog_pdf(cache_key):
                    return {'status': 'error', 'cache_key': cache_key, 'error': 'El proceso de generación terminó de forma inesperada (posible límite de memoria). Prueba seleccionando menos categorías.'}

    return status_data


@contextmanager
def _acquire_cache_lock(cache_key):
    paths = _cache_paths(cache_key)
    lock_file = open(paths['lock'], 'w', encoding='utf-8')
    try:
        if fcntl is not None:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()


def _build_product_whatsapp_url(product, wa_phone, greeting, website_url, category_name=None):
    """Genera la URL de WhatsApp pre-rellenada con el enlace web del producto para previsualizar su imagen."""
    p_title = str(product.title or 'Pieza 3D')
    if category_name:
        intro = f"Hola {greeting}, me interesa la pieza '{p_title}' del catálogo de {category_name}."
    else:
        intro = f"Hola {greeting}, me interesa la pieza '{p_title}' del catálogo."
    product_url = f"{website_url}{product.get_absolute_url()}" if product.slug else website_url
    msg = f"{intro}\n\n{product_url}"
    return f"https://wa.me/{wa_phone}?text={urllib.parse.quote(msg)}"


def _build_catalog_product_item(p, wa_phone, greeting, website_url, hero_uri, category_label, wa_category_name=None):
    """Construye el diccionario normalizado de un producto para las tarjetas del catálogo PDF."""
    p_title = str(p.title or 'Pieza 3D')
    wa_url = _build_product_whatsapp_url(p, wa_phone, greeting, website_url, category_name=wa_category_name)
    qr_b64 = generate_qr_base64(wa_url)
    img_uri = get_optimized_image_uri(p.main_image, max_dim=280, quality=72) or hero_uri

    p_price = float(p.price) if p.price is not None else 0.0
    price_formatted = f"{p_price:.2f}".replace('.', ',') + " €"

    sale_price_formatted = None
    if p.sale_price is not None:
        try:
            s_price = float(p.sale_price)
            sale_price_formatted = f"{s_price:.2f}".replace('.', ',') + " €"
        except (ValueError, TypeError):
            sale_price_formatted = None

    desc_text = (p.description or '').strip()
    short_desc = desc_text[:220] + ('...' if len(desc_text) > 220 else '')

    return {
        'id': p.id,
        'title': p_title,
        'is_pack': bool(p.is_pack),
        'dimensions': p.dimensions,
        'description': desc_text,
        'short_description': short_desc,
        'price': price_formatted,
        'is_on_sale': bool(p.is_on_sale and sale_price_formatted),
        'sale_price': sale_price_formatted,
        'image_b64': img_uri,
        'qr_b64': qr_b64,
        'wa_url': wa_url,
        'category_name': category_label,
    }


def build_catalog_context(
    category_slug=None,
    category_slugs=None,
    include_prices=True,
    include_descriptions=False,
    custom_title=None,
    custom_subtitle=None,
    custom_slogan=None,
    custom_description=None,
    branch=None,
    progress_callback=None,
):
    """Construye el contexto de datos para la plantilla del catálogo PDF agrupando por categoría."""
    from proprint3d.models import Category, Product, Branch

    def _emit_progress(pct, step):
        if progress_callback:
            try:
                progress_callback(pct, step)
            except Exception:
                pass

    _emit_progress(5, "Consultando piezas y categorías...")

    if not branch:
        branch = Branch.objects.filter(is_main=True, is_active=True).first()

    wa_phone = branch.whatsapp if branch else "34621042622"
    whatsapp_display = branch.display_phone_national if branch else "621 042 622"
    location = branch.display_location if branch else "Lliçà d'Amunt (Barcelona, España)"
    greeting = branch.greeting_name if branch else "ProPrint3D"
    website_url = "https://proprint3d.shop"

    static_dir = os.path.join(str(settings.BASE_DIR), 'static', 'images')
    logo_path = os.path.join(static_dir, 'logo_square.png')
    hero_path = os.path.join(static_dir, 'hero_3d_render.png')

    # Imágenes en disco cacheadas vía file:// para evitar saturación de HTML y RAM
    logo_uri = get_optimized_image_uri(logo_path, max_dim=220, quality=85) or get_optimized_image_uri(hero_path, max_dim=220, quality=78)
    hero_uri = get_optimized_image_uri(hero_path, max_dim=420, quality=78) or logo_uri

    slug_list = _normalize_slug_list(category_slug=category_slug, category_slugs=category_slugs)

    if slug_list:
        selected_categories = list(Category.objects.filter(slug__in=slug_list).order_by('name'))
    else:
        selected_categories = list(Category.objects.filter(is_private=False, products__is_active=True).distinct().order_by('name'))

    if slug_list and len(selected_categories) == 1:
        single_cat = selected_categories[0]
        category_name = single_cat.name
        category_description = single_cat.description or ""
    elif slug_list:
        category_name = " & ".join(c.name for c in selected_categories) or "Catálogo Personalizado"
        category_description = f"Colección especial combinada: {category_name}."
    else:
        category_name = "Catálogo General"
        category_description = "Selección de piezas técnicas, decorativas y funcionales fabricadas en nuestro taller."

    is_holiday = any('navidad' in (c.slug or '').lower() or 'navidad' in (c.name or '').lower() for c in selected_categories)

    display_title = custom_title.strip() if (custom_title and custom_title.strip()) else category_name
    display_subtitle = custom_subtitle.strip() if (custom_subtitle and custom_subtitle.strip()) else "Colección Exclusiva"
    display_slogan = custom_slogan.strip() if (custom_slogan and custom_slogan.strip()) else "Fabricado con calidad y precisión"
    display_description = custom_description.strip() if (custom_description and custom_description.strip()) else (
        category_description or "Piezas terminadas con tecnología FDM de alta definición, filamentos técnicos y revisión artesanal en cada pedido."
    )

    chunk_size = 3 if include_descriptions else 4

    # Precalcular total aproximado de piezas distintas para barra de progreso real
    if slug_list:
        estimated_total = Product.objects.filter(is_active=True, categories__in=selected_categories).distinct().count()
    else:
        estimated_total = Product.objects.filter(is_active=True).exclude(categories__is_private=True).distinct().count()
    estimated_total = max(estimated_total, 1)

    pages = []
    seen_product_ids = set()
    total_products_count = 0
    processed_count = 0

    for cat in selected_categories:
        cat_products_qs = cat.products.filter(is_active=True)
        if not cat.is_private:
            cat_products_qs = cat_products_qs.exclude(categories__is_private=True).distinct()
        cat_products_qs = cat_products_qs.order_by('title')
        cat_items = []

        for p in cat_products_qs:
            if p.id in seen_product_ids:
                continue
            seen_product_ids.add(p.id)
            cat_items.append(_build_catalog_product_item(
                p, wa_phone, greeting, website_url, hero_uri,
                category_label=cat.name,
                wa_category_name=cat.name,
            ))
            processed_count += 1
            if processed_count == 1 or processed_count % 5 == 0 or processed_count >= estimated_total:
                pct = 10 + int((min(processed_count, estimated_total) / estimated_total) * 55)
                _emit_progress(pct, f"Procesando piezas ({processed_count} / {estimated_total})...")

        if not cat_items:
            continue

        total_products_count += len(cat_items)

        for i in range(0, len(cat_items), chunk_size):
            slice_items = cat_items[i:i + chunk_size]
            rows = [slice_items[j:j + 2] for j in range(0, len(slice_items), 2)]
            pages.append({
                'category_name': cat.name,
                'products': slice_items,
                'product_rows': rows,
            })

    if not slug_list:
        orphan_qs = Product.objects.filter(is_active=True, categories__isnull=True).order_by('title')
        orphan_items = []
        for p in orphan_qs:
            if p.id in seen_product_ids:
                continue
            seen_product_ids.add(p.id)
            orphan_items.append(_build_catalog_product_item(
                p, wa_phone, greeting, website_url, hero_uri,
                category_label='Piezas Especiales',
                wa_category_name=None,
            ))
            processed_count += 1
            if processed_count % 5 == 0 or processed_count >= estimated_total:
                pct = 10 + int((min(processed_count, estimated_total) / estimated_total) * 55)
                _emit_progress(pct, f"Procesando piezas ({processed_count} / {estimated_total})...")

        if orphan_items:
            total_products_count += len(orphan_items)
            for i in range(0, len(orphan_items), chunk_size):
                slice_items = orphan_items[i:i + chunk_size]
                rows = [slice_items[j:j + 2] for j in range(0, len(slice_items), 2)]
                pages.append({
                    'category_name': 'Piezas Especiales',
                    'products': slice_items,
                    'product_rows': rows,
                })

    general_wa_msg = f"Hola {greeting}, he visto vuestro catálogo y me gustaría solicitar información."
    general_wa_url = f"https://wa.me/{wa_phone}?text={urllib.parse.quote(general_wa_msg)}"

    return {
        'category_name': display_title,
        'category_subtitle': display_subtitle,
        'category_description': display_description,
        'is_holiday': is_holiday,
        'pages': pages,
        'total_products': total_products_count,
        'logo_b64': logo_uri,
        'hero_b64': hero_uri,
        'current_year': datetime.now().year,
        'whatsapp_display': whatsapp_display,
        'general_wa_url': general_wa_url,
        'website_url': website_url,
        'slogan': display_slogan,
        'location': location,
        'branch': branch,
        'include_prices': bool(include_prices),
        'include_descriptions': bool(include_descriptions),
    }


def generate_catalog_pdf_to_cache(
    category_slug=None,
    category_slugs=None,
    include_prices=True,
    include_descriptions=False,
    custom_title=None,
    custom_subtitle=None,
    custom_slogan=None,
    custom_description=None,
    branch=None,
    force=False,
    cache_key=None,
):
    """
    Genera (o reutiliza desde caché persistente en disco) el archivo PDF del catálogo.
    Usa bloqueo por archivo para impedir ejecuciones paralelas duplicadas.
    Devuelve el dict con 'pdf_path', 'filename', 'cache_key', 'size_bytes', 'total_products'.
    """
    if not cache_key:
        cache_key = compute_catalog_cache_key(
            category_slug=category_slug,
            category_slugs=category_slugs,
            include_prices=include_prices,
            include_descriptions=include_descriptions,
            custom_title=custom_title,
            custom_subtitle=custom_subtitle,
            custom_slogan=custom_slogan,
            custom_description=custom_description,
            branch=branch,
        )

    if not force:
        cached = get_cached_catalog_pdf(cache_key)
        if cached:
            return cached

    paths = _cache_paths(cache_key)

    with _acquire_cache_lock(cache_key):
        if not force:
            cached = get_cached_catalog_pdf(cache_key)
            if cached:
                return cached

        started_ts = time.time()
        pid = os.getpid()

        def _update_status(progress, step):
            _write_json_file_atomic(paths['status'], {
                'status': 'running',
                'cache_key': cache_key,
                'pid': pid,
                'started_at': started_ts,
                'progress': progress,
                'step': step,
            })

        _update_status(5, 'Iniciando generación del catálogo...')

        try:
            context = build_catalog_context(
                category_slug=category_slug,
                category_slugs=category_slugs,
                include_prices=include_prices,
                include_descriptions=include_descriptions,
                custom_title=custom_title,
                custom_subtitle=custom_subtitle,
                custom_slogan=custom_slogan,
                custom_description=custom_description,
                branch=branch,
                progress_callback=_update_status,
            )
            _update_status(70, 'Maquetando páginas del catálogo...')
            html_string = render_to_string('catalog_pdf.html', context)

            _update_status(78, 'Renderizando documento PDF...')
            tmp_pdf_path = f"{paths['pdf']}.{os.getpid()}.tmp"
            weasyprint.HTML(
                string=html_string,
                base_url=str(settings.BASE_DIR),
            ).write_pdf(target=tmp_pdf_path)

            del html_string
            gc.collect()

            os.replace(tmp_pdf_path, paths['pdf'])

            clean_cat = sanitize_filename(context['category_name'])
            date_str = datetime.now().strftime('%Y%m%d')
            filename = f"Catalogo_ProPrint3D_{clean_cat}_{date_str}.pdf"
            size_bytes = os.path.getsize(paths['pdf'])
            total_products = context['total_products']

            meta = {
                'cache_key': cache_key,
                'filename': filename,
                'size_bytes': size_bytes,
                'total_products': total_products,
                'created_at': time.time(),
            }
            _write_json_file_atomic(paths['meta'], meta)
            _write_json_file_atomic(paths['status'], {
                'status': 'ready',
                'cache_key': cache_key,
                'filename': filename,
                'size_bytes': size_bytes,
                'total_products': total_products,
                'progress': 100,
                'step': '¡Catálogo listo!',
            })

            _prune_directory(get_catalog_pdf_cache_dir(), '.pdf', MAX_CACHED_PDFS)

            return {
                'cache_key': cache_key,
                'pdf_path': paths['pdf'],
                'filename': filename,
                'size_bytes': size_bytes,
                'total_products': total_products,
                'created_at': meta['created_at'],
            }
        except Exception as exc:
            _write_json_file_atomic(paths['status'], {
                'status': 'error',
                'cache_key': cache_key,
                'error': str(exc),
            })
            raise


def start_catalog_pdf_background_job(
    category_slug=None,
    category_slugs=None,
    include_prices=True,
    include_descriptions=False,
    custom_title=None,
    custom_subtitle=None,
    custom_slogan=None,
    custom_description=None,
    branch=None,
    force=False,
):
    """
    Lanza la generación del catálogo en un subproceso independiente para no bloquear
    Gunicorn ni retener memoria de Cairo/WeasyPrint en el worker web.
    """
    cache_key = compute_catalog_cache_key(
        category_slug=category_slug,
        category_slugs=category_slugs,
        include_prices=include_prices,
        include_descriptions=include_descriptions,
        custom_title=custom_title,
        custom_subtitle=custom_subtitle,
        custom_slogan=custom_slogan,
        custom_description=custom_description,
        branch=branch,
    )

    if not force:
        cached = get_cached_catalog_pdf(cache_key)
        if cached:
            return {'status': 'ready', 'cached': True, **cached}

    current_status = get_catalog_pdf_job_status(cache_key)
    if not force and current_status.get('status') in ('pending', 'running'):
        return {'status': 'generating', 'cached': False, 'cache_key': cache_key}

    paths = _cache_paths(cache_key)
    job_payload = {
        'cache_key': cache_key,
        'category_slug': category_slug,
        'category_slugs': _normalize_slug_list(category_slug=category_slug, category_slugs=category_slugs),
        'include_prices': bool(include_prices),
        'include_descriptions': bool(include_descriptions),
        'custom_title': (custom_title or '').strip(),
        'custom_subtitle': (custom_subtitle or '').strip(),
        'custom_slogan': (custom_slogan or '').strip(),
        'custom_description': (custom_description or '').strip(),
        'branch_slug': branch.slug if branch else None,
        'force': bool(force),
        'media_root': str(settings.MEDIA_ROOT),
    }
    _write_json_file_atomic(paths['job'], job_payload)
    _write_json_file_atomic(paths['status'], {
        'status': 'pending',
        'cache_key': cache_key,
        'started_at': time.time(),
        'progress': 2,
        'step': 'Preparando generación en segundo plano...',
    })

    manage_py = os.path.join(str(settings.BASE_DIR), 'manage.py')
    subprocess.Popen(
        [sys.executable, manage_py, 'generate_catalog_pdf_job', '--job-file', paths['job']],
        cwd=str(settings.BASE_DIR),
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    return {'status': 'generating', 'cached': False, 'cache_key': cache_key}


def generate_catalog_pdf_bytes(
    category_slug=None,
    category_slugs=None,
    include_prices=True,
    include_descriptions=False,
    custom_title=None,
    custom_subtitle=None,
    custom_slogan=None,
    custom_description=None,
    branch=None,
    force=False,
):
    """Genera o recupera de la caché en disco el PDF del catálogo y devuelve (pdf_bytes, filename)."""
    result = generate_catalog_pdf_to_cache(
        category_slug=category_slug,
        category_slugs=category_slugs,
        include_prices=include_prices,
        include_descriptions=include_descriptions,
        custom_title=custom_title,
        custom_subtitle=custom_subtitle,
        custom_slogan=custom_slogan,
        custom_description=custom_description,
        branch=branch,
        force=force,
    )
    with open(result['pdf_path'], 'rb') as f:
        pdf_bytes = f.read()
    return pdf_bytes, result['filename']
