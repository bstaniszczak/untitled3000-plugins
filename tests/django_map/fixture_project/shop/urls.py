from django.urls import path

from .views import OrderView, ProductListView, product_detail

app_name = "shop"

urlpatterns = [
    path("", ProductListView.as_view(), name="product-list"),
    path("p/<slug:slug>/", product_detail, name="product-detail"),
    path("orders/<int:pk>/", OrderView.as_view(template_name="shop/order.html"), name="order"),
]
