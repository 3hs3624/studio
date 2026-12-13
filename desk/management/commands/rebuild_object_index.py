from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Rebuild the extension-attribute search index from stored object extension values.'

    def handle(self, *args, **options):
        from desk.object_lists import rebuild
        self.stdout.write(f'Indexed {rebuild()} attribute values.')
