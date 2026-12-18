"""Print chatbot usage statistics from the anonymous query_logs collection.

Usage:
    uv run python -m scripts.query_stats --desde 2026-03-01 --hasta 2026-05-31 --por mes

Dates are inclusive and interpreted in Bolivia time (America/La_Paz).
"""

import argparse
from datetime import datetime, timedelta

import pytz

from src.api.services.query_log_service import QUERY_LOGS_COLLECTION
from src.mongo import get_mongo_db

BO_TZ = "America/La_Paz"
FORMATS = {"dia": "%Y-%m-%d", "semana": "%G-S%V", "mes": "%Y-%m"}


def parse_date(value: str) -> datetime:
    return pytz.timezone(BO_TZ).localize(datetime.strptime(value, "%Y-%m-%d"))


def query_stats(desde: datetime, hasta: datetime, por: str) -> dict:
    collection = get_mongo_db()[QUERY_LOGS_COLLECTION]
    match = {"created_at": {"$gte": desde, "$lt": hasta}}
    period = {"$dateToString": {"format": FORMATS[por], "date": "$created_at", "timezone": BO_TZ}}

    by_period = collection.aggregate(
        [
            {"$match": match},
            {
                "$group": {
                    "_id": period,
                    "total": {"$sum": 1},
                    "web": {"$sum": {"$cond": [{"$eq": ["$channel", "web"]}, 1, 0]}},
                    "telegram": {"$sum": {"$cond": [{"$eq": ["$channel", "telegram"]}, 1, 0]}},
                    "errores": {"$sum": {"$cond": [{"$eq": ["$status", "error"]}, 1, 0]}},
                }
            },
            {"$sort": {"_id": 1}},
        ]
    )
    by_topic = collection.aggregate(
        [
            {"$match": match},
            {"$unwind": "$topics"},
            {"$group": {"_id": "$topics", "total": {"$sum": 1}}},
            {"$sort": {"total": -1}},
        ]
    )
    return {"periods": list(by_period), "topics": list(by_topic)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Estadísticas de consultas al chatbot")
    parser.add_argument("--desde", required=True, help="Fecha inicial, AAAA-MM-DD")
    parser.add_argument("--hasta", required=True, help="Fecha final (incluida), AAAA-MM-DD")
    parser.add_argument("--por", choices=FORMATS.keys(), default="mes", help="Agrupar por")
    args = parser.parse_args()

    desde = parse_date(args.desde)
    hasta = parse_date(args.hasta) + timedelta(days=1)
    stats = query_stats(desde, hasta, args.por)

    print(f"{'Periodo':<12}{'Total':>8}{'Web':>8}{'Telegram':>10}{'Errores':>9}")
    total = 0
    for row in stats["periods"]:
        total += row["total"]
        print(
            f"{row['_id']:<12}{row['total']:>8}{row['web']:>8}"
            f"{row['telegram']:>10}{row['errores']:>9}"
        )
    print(f"{'TOTAL':<12}{total:>8}")

    if stats["topics"]:
        print("\nTemas más consultados:")
        for row in stats["topics"]:
            print(f"  {row['_id']:<28}{row['total']:>8}")


if __name__ == "__main__":
    main()
