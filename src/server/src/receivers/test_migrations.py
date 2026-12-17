from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from core.models import Manager, Player, User
from receivers.models import LegacyTokenUse, Receiver


class ReceiverMigrationTests(TransactionTestCase):
    def test_reverse_and_reapply_leave_existing_player_and_vote_key_intact(self):
        manager = Manager.objects.create(user=User.objects.create_user(username="owner"), name="Manager")
        player = Player.objects.create(manager=manager, name="Studio")
        Receiver.provision(player=player, name="Pi")
        LegacyTokenUse.objects.create(player=player)
        tables = {Receiver._meta.db_table, LegacyTokenUse._meta.db_table}
        try:
            MigrationExecutor(connection).migrate([("receivers", None)])
            self.assertTrue(tables.isdisjoint(connection.introspection.table_names()))
            self.assertEqual(Player.objects.get(pk=player.pk).token, player.token)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
        self.assertTrue(tables.issubset(connection.introspection.table_names()))
        self.assertFalse(Receiver.objects.exists())
        self.assertFalse(LegacyTokenUse.objects.exists())
        self.assertEqual(Player.objects.get(pk=player.pk).token, player.token)
