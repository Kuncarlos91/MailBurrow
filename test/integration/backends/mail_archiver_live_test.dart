// Only the disposable Mail-Archiver recipe supplies this fictional context.
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:mailburrow/archive_api.dart';
import 'package:mailburrow/archive_trust.dart';
import 'package:mailburrow/certificate_import.dart';
import 'package:mailburrow/search_filters.dart';

import 'mail_archiver_fault_checks.dart';

void main() {
  final contextPath = Platform.environment['MAILBURROW_MA_CONTEXT'];
  test(
    'Mail-Archiver disposable fixtures exercise the real adapter over HTTPS',
    () async {
      final contextFile = File(contextPath!);
      final context =
          jsonDecode(await contextFile.readAsString()) as Map<String, dynamic>;
      expect(context.keys.toSet(), {
        'reader_token',
        'revoked_reader_token',
        'expired_reader_token',
        'own_account',
        'other_account',
        'own_message',
        'own_attachment',
        'own_attachment_bytes',
        'other_message',
        'other_attachment',
        'server',
        'ca_file',
        'receipt',
        'server_version',
      });
      final serverVersion = context['server_version'] as String;
      expect(serverVersion, anyOf('2611.2', '2611.3'));
      final server = Uri.parse(context['server'] as String);
      expect(server.scheme, 'https');
      expect(server.host, '127.0.0.1');
      expect(
        server.hasQuery || server.hasFragment || server.userInfo.isNotEmpty,
        isFalse,
      );
      expect(server.path, isEmpty);
      final directory = contextFile.parent;
      final cert = File(context['ca_file'] as String);
      final receipt = File(context['receipt'] as String);
      expect(cert.parent.path, directory.path);
      expect(receipt.parent.path, directory.path);
      expect(await receipt.exists(), isFalse);
      final imported = readCertificateFile(await cert.readAsBytes());
      expect(imported, isA<CertificateAccepted>());
      final trust = ArchiveTrust((imported as CertificateAccepted).details.der);
      final token = context['reader_token'] as String;
      final own = context['own_account'] as String;
      final other = context['other_account'] as String;
      expect(own, '1');
      expect(other, '2');

      final untrusted = ArchiveApi(server, token);
      try {
        await expectLater(
          untrusted.accounts(),
          throwsA(isA<HandshakeException>()),
        );
      } finally {
        untrusted.close();
      }
      for (final refusedToken in [
        'fixture-invalid-reader',
        context['revoked_reader_token'] as String,
        context['expired_reader_token'] as String,
      ]) {
        final refused = ArchiveApi(server, refusedToken, trust: trust);
        try {
          await expectLater(
            refused.accounts(),
            throwsA(
              isA<ArchiveFailure>().having((e) => e.status, 'status', 401),
            ),
          );
        } finally {
          refused.close();
        }
      }

      final api = ArchiveApi(server, token, trust: trust);
      final output = Directory('${directory.path}/downloads');
      await output.create();
      var check = 'accounts';
      try {
        final accounts = await api.accounts();
        expect(accounts.map((account) => account.id).toList(), [own]);
        check = 'stats';
        final stats = await api.stats();
        expect([stats.emails, stats.accounts, stats.attachments], [40, 1, 6]);
        check = 'folders';
        final folders = await api.folders(own);
        expect(folders.map((folder) => folder.path), contains('INBOX/Family'));
        check = 'browse_and_paging';
        final first = await api.emails(own, '', 1);
        final second = await api.emails(own, '', 2);
        expect(first.totalItems, 40);
        expect(first.totalPages, 2);
        expect(first.page, 1);
        expect(second.page, 2);
        expect(first.items.length, 25);
        expect(second.items.length, 15);
        final messages = [...first.items, ...second.items];
        expect(messages.map((message) => message.id).toSet(), {
          for (var id = 1; id <= 40; id++) '$id',
        });
        check = 'search';
        final found = await api.emails(own, 'clockwork', 1);
        expect(found.totalItems, 1);
        expect(found.items.single.id, '23');
        check = 'message';
        final body = await api.message(found.items.single.id);
        expect(
          '${body.textBody} ${body.htmlBody}'.toLowerCase(),
          contains('clockwork'),
        );
        check = 'folder_filter';
        final family = await api.emails(own, '', 1, folder: 'INBOX/Family');
        expect(family.items, isNotEmpty);
        expect(
          family.items.every(
            (message) => messages.any((m) => m.id == message.id),
          ),
          isTrue,
        );
        // The SQL fixture maps the one absent demo date to the epoch explicitly.
        check = 'date_and_sort';
        final oldest = await api.emails(
          own,
          '',
          1,
          filters: const SearchFilters(sortOrder: 'asc'),
        );
        expect(oldest.items.first.id, '16');
        final dated = await api.emails(
          own,
          '',
          1,
          filters: SearchFilters(
            from: DateTime(2026, 10, 28),
            to: DateTime(2026, 10, 28),
          ),
        );
        expect(dated.items, isNotEmpty);
        expect(
          dated.items.every(
            (message) => message.sentDate!.startsWith('2026-10-28'),
          ),
          isTrue,
        );

        check = 'attachment';
        final sampled = await api.message(context['own_message'] as String);
        final attachmentId = context['own_attachment'] as String;
        final attachment = sampled.attachments.singleWhere(
          (item) => item.id == attachmentId,
        );
        final destination = File('${output.path}/attachment.bin');
        await api.downloadAttachment(
          context['own_message'] as String,
          attachmentId,
          destination,
        );
        final downloaded = await destination.readAsBytes();
        expect(downloaded.length, attachment.size);
        expect(base64Encode(downloaded), context['own_attachment_bytes']);
        await destination.delete();

        check = 'foreign_search';
        final foreignSearch = await api.emails(other, '', 1);
        expect(foreignSearch.totalItems, 0);
        expect(foreignSearch.items, isEmpty);
        final leak = await api.emails(own, 'wholesale', 1);
        expect(leak.totalItems, 0);
        expect(leak.items, isEmpty);
        check = 'unscoped_search';
        final unscoped = await api.get('emails', {
          'q': '',
          'page': '1',
          'pageSize': '25',
        });
        expect(unscoped['totalItems'], 40);
        expect(
          (unscoped['items'] as List).every(
            (row) => int.parse('${row['id']}') <= 40,
          ),
          isTrue,
        );
        for (final read in [
          () => api.folders(other),
          () => api.message(context['other_message'] as String),
        ]) {
          await expectLater(
            read(),
            throwsA(
              isA<ArchiveFailure>().having(
                (e) => e.status,
                'status',
                anyOf(403, 404),
              ),
            ),
          );
        }
        final foreignFile = File('${output.path}/foreign.bin');
        await expectLater(
          api.downloadAttachment(
            context['other_message'] as String,
            context['other_attachment'] as String,
            foreignFile,
          ),
          throwsA(
            isA<ArchiveFailure>().having(
              (e) => e.status,
              'status',
              anyOf(403, 404),
            ),
          ),
        );
        expect(await foreignFile.exists(), isFalse);

        await checkMailArchiverTransportFaults(
          server: server,
          trust: trust,
          own: own,
          messageId: context['own_message'] as String,
          attachmentId: attachmentId,
          attachmentSize: attachment.size,
          directory: output,
        );
        await receipt.writeAsString(
          jsonEncode({
            'schema_version': 4,
            'expired_reader_refused': true,
            'server_version': serverVersion,
            'fault_checks': mailArchiverFaultChecks,
            'checks': [
              'accounts',
              'folders',
              'browse',
              'paging',
              'search',
              'message',
              'attachment',
              'stats',
              'authentication',
              'account_isolation',
              'tls_verification',
            ],
          }),
        );
      } on ArchiveFailure catch (error) {
        fail('Mail-Archiver $check returned HTTP ${error.status}');
      } finally {
        api.close();
        await output.delete(recursive: true);
      }
    },
    timeout: const Timeout(Duration(minutes: 4)),
    skip: contextPath == null
        ? 'Run tools/compatibility/mail_archiver_recipe.py --run for an isolated fictional server.'
        : false,
  );
}
