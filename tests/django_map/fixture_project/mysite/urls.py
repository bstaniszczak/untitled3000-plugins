from blog import views as blog_views
from django.conf.urls.i18n import i18n_patterns
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", blog_views.home, name="home"),
    path("blog/", include("blog.urls")),
    path("old-blog/", include("blog.urls", namespace="old-blog")),
    path("go/", RedirectView.as_view(url="/blog/"), name="go"),
]

urlpatterns += i18n_patterns(
    path("shop/", include("shop.urls")),
)
