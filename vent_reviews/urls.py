from django.urls import path, re_path

from . import views

# A token starts `rv_`, so a thing whose slug is "report" is not mistaken for one.
urlpatterns = [
    path('waiting/', views.waiting, name='reviews_waiting'),
    re_path(r'^(?P<token>rv_[a-z0-9]+)/report/$', views.report_review, name='review_report'),
    re_path(r'^(?P<token>rv_[a-z0-9]+)/moderate/$', views.moderate_review,
            name='review_moderate'),
    path('<str:kind>/<str:ref>/', views.thing_reviews, name='thing_reviews'),
]
