from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.generic import DetailView, TemplateView

from .models import Order, Product


class ProductListView(TemplateView):
    template_name = "shop/product_list.html"


@never_cache
def product_detail(request: HttpRequest, slug: str) -> HttpResponse:
    product = get_object_or_404(Product, slug=slug)
    return render(request, "shop/product_detail.html", {"product": product})


class OrderView(DetailView):
    model = Order
