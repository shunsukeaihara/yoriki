"""スケジュールを今動かす（docs/development.md §6.4。E2E）。

入口の次の予定時刻を今にして、実際の発火の処理（`task.schedule.fire_schedule`）を通す。予定時刻を待たずに、受付の記録・
Run・始められなかったときの知らせを確かめるために使う。ログインしている本人が管理できるタスクのスケジュールの入口だけ。
app/urls.py が DEBUG のときだけ入れる。
"""

from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST

from task.models import TaskAction, TriggerBinding
from task.schedule import fire_schedule


@require_POST
def fire(request: HttpRequest, uid: str) -> JsonResponse:
    user = request.user
    if not user.is_authenticated:
        return JsonResponse({"detail": "ログインしてください"}, status=401)
    binding = TriggerBinding.objects.alive().select_related("task").filter(uid=uid).first()
    if binding is None or not binding.is_schedule or not binding.task.can(user, TaskAction.MANAGE):
        return JsonResponse({"detail": "スケジュールの入口が見つかりません"}, status=404)
    now = timezone.now()
    TriggerBinding.objects.filter(pk=binding.pk).update(next_fire_at=now)
    receipt = fire_schedule(binding.pk, now)
    if receipt is None:
        # 入口の停止中・タスクの削除等で動かさなかった
        return JsonResponse({"detail": "動かしませんでした（入口の停止中など）"}, status=409)
    return JsonResponse(
        {"receipt": receipt.uid, "run": receipt.run.uid if receipt.run else None, "failure": receipt.failure}
    )
