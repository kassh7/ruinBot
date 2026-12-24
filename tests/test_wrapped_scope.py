import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from cogs.wrapped import (Wrapped, can_scan_channel, public_channel, gif_preview_channel,
                          discover_channels, scope_diagnostic)
from utils.wrapped_checkpoint import VERSION
from test_wrapped import mock_channel, mock_guild, mock_thread, message, iter_async, ts


def perms(view=True,history=True):
    return discord.Permissions(view_channel=view,read_message_history=history,
                               send_messages=True,attach_files=True)


def person(id,bot=False):
    m=MagicMock()
    m.id=id
    m.bot=bot
    return m


class AudienceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        guild=mock_guild()
        self.guild=guild
        self.owner,self.alice,self.bob,self.guest=[person(i) for i in range(1,5)]
        guild.me=person(99,True)
        guild.default_role=person(100)
        guild.members=[self.owner,self.alice,self.bob,self.guest,guild.me]
        guild.chunked=True
        guild.get_member.side_effect=lambda uid:next((m for m in guild.members if m.id==uid),None)
        self.dest,self.chat,self.staff,self.hidden,self.age,self.ignored,self.categorized=[mock_channel(i) for i in range(10,17)]
        self.dest.name="general";self.chat.name="chat";self.staff.name="staff";self.hidden.name="secret-hidden"
        self.age.name="age-restricted";self.ignored.name="ignored";self.categorized.name="category-child"
        self.age.is_nsfw.return_value=True
        self.categorized.category_id=777
        self.chat.overwrites={MagicMock():discord.PermissionOverwrite(read_message_history=False)}
        def shared(member):
            # @everyone may see the channel but lacks history. Actual member
            # roles restore Read Message History; a guest cannot view target.
            if member is guild.default_role:return perms(True,False)
            if member is self.guest:return perms(False,False)
            return perms()
        self.dest.permissions_for.side_effect=shared
        self.chat.permissions_for.side_effect=shared
        self.ignored.permissions_for.side_effect=shared
        self.categorized.permissions_for.side_effect=shared
        self.staff.permissions_for.side_effect=lambda m:perms(m in (self.owner,guild.me),m in (self.owner,guild.me))
        self.hidden.permissions_for.side_effect=lambda m:perms(m is guild.me,m is guild.me)
        guild.text_channels=[self.dest,self.chat,self.staff,self.hidden,self.age,self.ignored,self.categorized]
        self.thread=mock_thread(30,self.chat)
        self.thread.name="public-chat-thread"
        self.ignored_thread=mock_thread(31,self.ignored)
        self.ignored_thread.name="ignored-child"
        self.category_thread=mock_thread(32,self.categorized)
        self.category_thread.name="categorized-thread"
        guild.active_threads.return_value=[self.thread,self.ignored_thread,self.category_thread]
        guild.get_thread.side_effect=lambda cid:next((t for t in (self.thread,self.ignored_thread,self.category_thread) if t.id==cid),None)

    async def test_ignore_list_is_the_only_policy_filter(self):
        # The owner and bot can read this channel despite unrelated member
        # permission overrides. Other members' access no longer filters it.
        self.assertTrue(public_channel(self.chat,self.guild,self.owner))
        result=await discover_channels(self.guild,self.owner,{self.ignored.id,777})
        self.assertEqual({c.id for c in result},{10,11,12,14,30})
        self.assertTrue(public_channel(self.staff,self.guild,self.owner))
        self.assertTrue(public_channel(self.age,self.guild,self.owner))
        # Count age-restricted GIF shares, but don't duplicate actual imagery.
        self.assertFalse(gif_preview_channel(self.age,self.guild,self.owner))

    async def test_member_changes_do_not_change_scope_but_owner_access_does(self):
        excluded={self.ignored.id,777}
        config={"excluded_channels":list(excluded)}
        with patch("cogs.wrapped.load_config",return_value=config):
            self.assertTrue(await Wrapped.scope_unchanged(self.guild,self.owner,[self.chat],excluded,self.dest))
            original=self.dest.permissions_for.side_effect
            self.dest.permissions_for.side_effect=lambda member:perms(True,False) if member is self.guest else original(member)
            self.assertTrue(await Wrapped.scope_unchanged(self.guild,self.owner,[self.chat],excluded,self.dest))
            shared=self.chat.permissions_for.side_effect
            self.chat.permissions_for.side_effect=lambda m:perms(False,False) if m is self.owner else shared(m)
            self.assertFalse(await Wrapped.scope_unchanged(self.guild,self.owner,[self.chat],excluded,self.dest))

    async def test_diagnostic_reports_exact_exclusions_and_does_not_read_messages(self):
        text=await scope_diagnostic(self.guild,self.owner,self.dest,{self.ignored.id,777})
        self.assertIn("#chat (11) | Bevonva",text)
        self.assertIn("#staff (12) | Bevonva",text)
        self.assertIn("#age-restricted (14) | Bevonva | korhatáros",text)
        self.assertIn("Kizárva a konfigurációban",text)
        self.assertNotIn("secret-hidden",text)
        for channel in self.guild.text_channels: channel.history.assert_not_called()

    async def test_private_threads_require_actual_membership(self):
        thread=mock_thread(50,self.chat,True)
        thread.name="private-thread"
        thread.fetch_member=AsyncMock(return_value=MagicMock())
        self.assertTrue(await can_scan_channel(thread,self.guild,self.owner))
        self.assertEqual(thread.fetch_member.await_count,2)
        thread.fetch_member.side_effect=discord.NotFound(MagicMock(status=404,reason="Not Found"),"not a member")
        self.assertFalse(await can_scan_channel(thread,self.guild,self.owner))

    async def test_accessible_private_archive_is_included(self):
        archive=mock_thread(56,self.chat,True)
        archive.name="private-archive"
        archive.fetch_member=AsyncMock(return_value=MagicMock())
        self.chat.archived_threads.side_effect=lambda **kw: iter_async([archive] if kw.get("private") else [])
        result=await discover_channels(self.guild,self.owner,{self.ignored.id,777})
        self.assertIn(56,{c.id for c in result})
        self.chat.archived_threads.assert_any_call(limit=None,private=True,joined=True)
        self.ignored.archived_threads.assert_not_called()

    async def test_empty_prep_does_not_overwrite_checkpoint(self):
        cog=Wrapped(MagicMock())
        status=AsyncMock()
        with patch("cogs.wrapped.load_config",return_value=None),patch("cogs.wrapped.load_checkpoint",return_value=None),patch("cogs.wrapped.save_checkpoint") as save:
            await cog.run_prepare(self.guild,self.owner,status,2026,ts(2026,12,24),False,self.dest)
            save.assert_not_called()
        self.assertIn("0 üzenet",status.edit.call_args.kwargs["content"])
        self.assertIn("Nem mentettem",status.edit.call_args.kwargs["content"])
        self.assertEqual(VERSION,5)

    async def test_nonempty_prep_scans_actual_members_shared_chats_and_saves(self):
        self.chat.history.side_effect=lambda **kw:iter_async([message(1,self.alice.id,date=ts(2026,3,1))])
        cog=Wrapped(MagicMock())
        status=AsyncMock()
        with patch("cogs.wrapped.load_config",return_value={"excluded_channels":[self.ignored.id,777],"year":2025}),patch("cogs.wrapped.load_checkpoint",return_value=None),patch("cogs.wrapped.save_checkpoint") as save:
            await cog.run_prepare(self.guild,self.owner,status,2026,ts(2026,12,24),False,self.dest)
            save.assert_called_once()
            self.assertEqual(save.call_args.args[1].messages,1)
        self.staff.history.assert_called()
        self.ignored.history.assert_not_called()

    async def test_scope_command_is_owner_only_and_dm_only(self):
        bot=MagicMock()
        bot.is_owner=AsyncMock(return_value=True)
        cog=Wrapped(bot)
        interaction=MagicMock()
        interaction.guild=self.guild
        interaction.channel=self.dest
        interaction.user=self.owner
        interaction.user.send=AsyncMock()
        interaction.response.defer=AsyncMock()
        interaction.response.send_message=AsyncMock()
        interaction.edit_original_response=AsyncMock()
        with patch("cogs.wrapped.load_config",return_value=None):
            await Wrapped.wrapped_scope.callback(cog,interaction)
        interaction.user.send.assert_awaited_once()
        self.dest.send.assert_not_awaited()
        bot.is_owner.return_value=False
        await Wrapped.wrapped_scope.callback(cog,interaction)
        interaction.user.send.assert_awaited_once()
        interaction.response.send_message.assert_awaited_once()
        self.assertTrue(cog.wrapped_scope.guild_only)
        self.assertEqual(cog.wrapped_scope.default_permissions.value,0)
