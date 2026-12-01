from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views.decorators.http import require_GET
from django.views.generic import DetailView, ListView

from .models import Post


def home(request: HttpRequest) -> HttpResponse:
    return redirect("blog:post-list")


class PostListView(ListView):
    model = Post


class PostDetailView(DetailView):
    model = Post
    template_name = "blog/post_detail.html"


@login_required
@require_GET
def archive(request: HttpRequest, year: int) -> HttpResponse:
    return render(request, "blog/archive.html", {"year": year})


def api_posts(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"next": reverse("blog:api:post", args=[1])})


def api_post(request: HttpRequest, pk: str) -> HttpResponse:
    return TemplateResponse(request, "blog/post_detail.html", {"pk": pk})
