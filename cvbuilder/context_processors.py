from django.conf import settings


def app_settings(request):
    return {
        "ALLOW_SIGNUP": settings.ALLOW_SIGNUP,
        "AI_ENABLED": settings.AI_ENABLED,
    }
