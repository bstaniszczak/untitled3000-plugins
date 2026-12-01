from django.urls import include, path, re_path

from . import views

app_name = "blog"

api_patterns = [
    path("posts/", views.api_posts, name="posts"),
    re_path(r"^posts/(?P<pk>[0-9]+)/$", views.api_post, name="post"),
]

urlpatterns = [
    path("", views.PostListView.as_view(), name="post-list"),
    path("<int:pk>/", views.PostDetailView.as_view(), name="post-detail"),
    path("archive/<int:year>/", views.archive, name="archive"),
    path("api/", include((api_patterns, "api"))),
]
