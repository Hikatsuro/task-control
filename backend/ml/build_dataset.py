import csv
import os
import random
import sys
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.db import transaction
from django.utils import timezone

from core.models import Project, Role, Task, TaskEvent, User

OPEN_STATUSES = {
    Task.Status.TODO,
    Task.Status.IN_PROGRESS,
    Task.Status.REVIEW,
}

PRIORITY_MAP = {
    "low": 1,
    "medium": 2,
    "high": 3,
}

STATUS_MAP = {
    Task.Status.TODO: 0,
    Task.Status.IN_PROGRESS: 1,
    Task.Status.REVIEW: 2,
    Task.Status.DONE: 3,
}


def count_returns_for_task(task_obj: Task) -> int:
    """Считает число возвратов задачи на доработку по истории событий TaskEvent."""
    return TaskEvent.objects.filter(task=task_obj).filter(
        text__icontains="доработ"
    ).count() + TaskEvent.objects.filter(task=task_obj).filter(
        text__icontains="вернул"
    ).count()


def extract_db_rows():
    """Извлекает признаки и метку из существующих задач в БД."""
    now = timezone.now()
    today = timezone.localdate()

    all_tasks = list(Task.objects.select_related("assignee", "project").all())
    open_tasks_by_assignee = {}
    for t in all_tasks:
        if t.assignee_id and t.status in OPEN_STATUSES:
            open_tasks_by_assignee[t.assignee_id] = open_tasks_by_assignee.get(t.assignee_id, 0) + 1

    rows = []
    for t in all_tasks:
        if t.due_date is not None:
            days_until_due = (t.due_date - today).days
        else:
            days_until_due = 0

        assignee_load = open_tasks_by_assignee.get(t.assignee_id, 0) if t.assignee_id else 0
        return_count = count_returns_for_task(t)

        # Метка: задача закрыта позже срока (1 — да, 0 — нет)
        if t.status == Task.Status.DONE and t.due_date is not None:
            completed_date = t.completed_at.date() if t.completed_at else now.date()
            closed_late = int(completed_date > t.due_date)
        elif t.due_date is not None and t.status != Task.Status.DONE and today > t.due_date:
            closed_late = 1
        else:
            closed_late = 0

        rows.append({
            "task_id": t.id,
            "days_until_due": days_until_due,
            "priority": t.priority or "medium",
            "priority_code": PRIORITY_MAP.get(t.priority or "medium", 2),
            "status": t.status,
            "status_code": STATUS_MAP.get(t.status, 0),
            "assignee_open_tasks": assignee_load,
            "return_count": return_count,
            "closed_late": closed_late,
            "is_synthetic": 0,
        })

    return rows


def generate_synthetic_rows(n_samples: int = 200, seed: int = 42):
    """
    Генерирует синтетические записи задач для расширения малой демо-выборки.
    Логика генерации учитывает влияние загрузки, возвратов и срока на риск просрочки.
    """
    rng = random.Random(seed)
    priorities = ["low", "medium", "high"]
    statuses = [
        Task.Status.TODO,
        Task.Status.IN_PROGRESS,
        Task.Status.REVIEW,
        Task.Status.DONE,
    ]

    synthetic_rows = []
    for idx in range(1, n_samples + 1):
        days_until_due = rng.randint(-14, 21)
        priority = rng.choices(priorities, weights=[0.25, 0.5, 0.25])[0]
        status = rng.choices(statuses, weights=[0.2, 0.25, 0.15, 0.4])[0]
        assignee_open_tasks = rng.randint(0, 12)
        return_count = rng.choices([0, 1, 2, 3, 4], weights=[0.55, 0.25, 0.12, 0.05, 0.03])[0]

        # Вероятность закрытия позже срока растёт при малом/отрицательном запасе дней,
        # высокой загрузке исполнителя и частых возвратах на доработку
        risk_score = (
            (-0.14 * days_until_due)
            + (0.18 * assignee_open_tasks)
            + (0.45 * return_count)
            + (0.25 if priority == "high" else 0.0)
            - 1.1
        )
        prob_late = 1.0 / (1.0 + pow(2.718281828, -risk_score))
        closed_late = int(rng.random() < prob_late)

        synthetic_rows.append({
            "task_id": f"syn_{idx}",
            "days_until_due": days_until_due,
            "priority": priority,
            "priority_code": PRIORITY_MAP[priority],
            "status": status,
            "status_code": STATUS_MAP[status],
            "assignee_open_tasks": assignee_open_tasks,
            "return_count": return_count,
            "closed_late": closed_late,
            "is_synthetic": 1,
        })

    return synthetic_rows


def persist_synthetic_tasks_to_db(n_tasks: int = 30, seed: int = 42):
    """
    Опционально записывает синтетические задачи прямо в БД Django,
    если они нужны для тестов или демонстрации в интерфейсе.
    """
    rng = random.Random(seed)
    today = timezone.localdate()
    now = timezone.now()

    projects = list(Project.objects.all())
    employees = list(User.objects.filter(role=Role.EMPLOYEE))
    manager = User.objects.filter(role=Role.MANAGER).first()

    if not projects or not employees:
        return 0

    created_count = 0
    with transaction.atomic():
        for i in range(1, n_tasks + 1):
            title = f"[Синтетика] Задача #{i}"
            if Task.objects.filter(title=title).exists():
                continue

            proj = rng.choice(projects)
            assignee = rng.choice(employees)
            days = rng.randint(-10, 14)
            priority = rng.choice(["low", "medium", "high"])
            status = rng.choice([
                Task.Status.TODO,
                Task.Status.IN_PROGRESS,
                Task.Status.REVIEW,
                Task.Status.DONE,
            ])
            returns = rng.choice([0, 0, 1, 2])
            is_late = (days < 0 and status != Task.Status.DONE) or (days < -2 and status == Task.Status.DONE)

            t = Task.objects.create(
                project=proj,
                title=title,
                description="Синтетическая задача, сгенерированная для расширения обучающего ML-датасета.",
                assignee=assignee,
                created_by=manager or proj.manager,
                status=status,
                priority=priority,
                due_date=today + timedelta(days=days),
                completed_at=(now - timedelta(days=max(0, -days - (2 if is_late else 0))))
                if status == Task.Status.DONE
                else None,
            )
            TaskEvent.objects.create(
                task=t,
                author=manager or proj.manager,
                text="Задача создана (синтетические данные для ML)",
            )
            for _ in range(returns):
                TaskEvent.objects.create(
                    task=t,
                    author=manager or proj.manager,
                    text="На проверке → В работе. Возвращена на доработку (синтетика)",
                )
            created_count += 1

    return created_count


def build_dataset(output_path: Path, synthetic_count: int = 191, save_synthetic_to_db: bool = False):
    if save_synthetic_to_db:
        persist_synthetic_tasks_to_db(n_tasks=min(synthetic_count, 50))

    real_rows = extract_db_rows()
    syn_rows = generate_synthetic_rows(n_samples=synthetic_count)
    dataset = real_rows + syn_rows

    fieldnames = [
        "task_id",
        "days_until_due",
        "priority",
        "priority_code",
        "status",
        "status_code",
        "assignee_open_tasks",
        "return_count",
        "closed_late",
        "is_synthetic",
    ]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(dataset)

    return dataset, len(real_rows), len(syn_rows)


if __name__ == "__main__":
    out_file = Path(__file__).resolve().parent / "task_dataset.csv"
    rows, n_real, n_syn = build_dataset(
        output_path=out_file,
        synthetic_count=191,
        save_synthetic_to_db=False,  # Поставьте True, если нужно записать часть синтетики в БД
    )
    late_count = sum(r["closed_late"] for r in rows)
    print(f"Датасет сохранён: {out_file}")
    print(f"Всего строк: {len(rows)} (из БД: {n_real}, синтетических: {n_syn})")
    print(f"Положительных меток (closed_late=1): {late_count} ({late_count / max(1, len(rows)):.1%})")