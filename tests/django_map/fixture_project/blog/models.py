from django.db import models


class TimeStamped(models.Model):
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class Tag(models.Model):
    name = models.CharField(max_length=50, unique=True)


class Post(TimeStamped):
    title = models.CharField(max_length=200)
    summary = models.TextField(blank=True)
    tags = models.ManyToManyField(Tag, related_name="posts")


class FeaturedPost(Post):
    class Meta:
        proxy = True
