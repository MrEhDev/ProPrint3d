from django.core.cache import cache
from .models import Cart, Category, Branch

CATEGORIES_CACHE_KEY = 'proprint3d:all_categories'
BRANCHES_CACHE_KEY = 'proprint3d:all_branches'


def cart_context(request):
    cart_item_count = 0
    cart_total_price = 0

    session_key = getattr(request.session, 'session_key', None)
    if session_key:
        cart = Cart.objects.prefetch_related('items__product').filter(session_key=session_key).first()
        if cart:
            items = list(cart.items.all())
            cart_item_count = sum(item.quantity for item in items)
            cart_total_price = sum(item.total_price for item in items)

    all_categories = cache.get_or_set(
        CATEGORIES_CACHE_KEY,
        lambda: list(Category.objects.all().order_by('name')),
        300,
    )
    user = getattr(request, 'user', None)
    if not (user and user.is_staff):
        all_categories = [c for c in all_categories if not getattr(c, 'is_private', False)]

    return {
        'cart_item_count': cart_item_count,
        'cart_total_price': cart_total_price,
        'all_categories': all_categories,
    }


def branch_context(request):
    """
    Context processor para inyectar la sede activa (España vs Canarias)
    en todas las plantillas de la web pública y panel usando caché en memoria.
    """
    all_branches = cache.get_or_set(
        BRANCHES_CACHE_KEY,
        lambda: list(Branch.objects.filter(is_active=True).order_by('-is_main', 'name')),
        300,
    )
    branches_by_slug = {b.slug: b for b in all_branches}

    # 1. Detectar si viene por parámetro GET (?sede=canarias o ?branch=canarias)
    param_branch = request.GET.get('sede') or request.GET.get('sucursal') or request.GET.get('branch')
    if param_branch:
        param_clean = param_branch.strip().lower()
        if param_clean in branches_by_slug:
            request.session['branch_slug'] = param_clean

    # 2. Obtener la sede desde la sesión
    branch_slug = request.session.get('branch_slug') if getattr(request.session, 'session_key', None) or param_branch else None
    current_branch = branches_by_slug.get(branch_slug) if branch_slug else None

    # 3. Si no hay sede en sesión o no es válida, recurrir a la principal (España)
    if not current_branch:
        current_branch = next((b for b in all_branches if b.is_main), None) or (all_branches[0] if all_branches else None)

    whatsapp_number = current_branch.whatsapp if current_branch else "34621042622"
    greeting_name = current_branch.greeting_name if current_branch else "ProPrint3D"

    return {
        'current_branch': current_branch,
        'all_branches': all_branches,
        'current_whatsapp': whatsapp_number,
        'current_greeting': greeting_name,
        'is_canarias': bool(current_branch and current_branch.slug == 'canarias'),
    }

