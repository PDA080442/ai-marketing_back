from django.core.management.base import BaseCommand
from crawl.models import PageSnapshot
from crawl.services.text.chunk_store import ensure_chunks_for_snapshot


class Command(BaseCommand):
    help = "(Re)build PageTextChunk for snapshots"

    def add_arguments(self, parser):
        parser.add_argument("--max-tokens", type=int, default=1200)
        parser.add_argument("--min-tokens", type=int, default=300)
        parser.add_argument("--overlap", type=int, default=1)
        parser.add_argument("--replace", action="store_true", default=False)
        parser.add_argument("--ids", nargs="*", type=int, help="Specific snapshot IDs")

    def handle(self, *args, **opts):
        qs = PageSnapshot.objects.all()
        if opts.get("ids"):
            qs = qs.filter(id__in=opts["ids"])
        total = 0
        for snap in qs.iterator():
            n = ensure_chunks_for_snapshot(
                snap,
                max_tokens=opts["max_tokens"],
                min_tokens=opts["min_tokens"],
                overlap_sentences=opts["overlap"],
                replace_existing=opts["replace"] or False,
            )
            self.stdout.write(f"snapshot={snap.id}: chunks={n}")
            total += n
        self.stdout.write(self.style.SUCCESS(f"done, total chunks={total}"))
