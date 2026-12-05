"""Explicit identities for view tests; production authorization is never disabled."""
from django.contrib.auth import get_user_model


def login_admin(client, username='view-test-admin'):
    user, _ = get_user_model().objects.get_or_create(
        username=username, defaults={'is_staff': True, 'is_active': True},
    )
    if not user.is_staff or not user.is_active:
        user.is_staff = True
        user.is_active = True
        user.save(update_fields=['is_staff', 'is_active'])
    client.force_login(user)
    return user


def login_superuser(client, username='view-test-superuser'):
    """超级管理员：能取消定时/命令行发起（requested_by 为空）的任务。

    只有超管能碰不是自己发起的任务，所以「取消」类用例必须用它，
    普通管理员会拿到 403，而不是被测的那条分支。
    """
    user, _ = get_user_model().objects.get_or_create(
        username=username,
        defaults={'is_staff': True, 'is_superuser': True, 'is_active': True},
    )
    changed = []
    for field in ('is_staff', 'is_superuser', 'is_active'):
        if not getattr(user, field):
            setattr(user, field, True)
            changed.append(field)
    if changed:
        user.save(update_fields=changed)
    client.force_login(user)
    return user


def login_reader(client, username='view-test-reader'):
    user, _ = get_user_model().objects.get_or_create(username=username)
    client.force_login(user)
    return user
