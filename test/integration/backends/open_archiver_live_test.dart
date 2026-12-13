// Only the disposable Open Archiver recipe supplies this fictional context.
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:mailburrow/archive_api.dart';
import 'package:mailburrow/archive_trust.dart';
import 'package:mailburrow/certificate_import.dart';
import 'package:mailburrow/open_archiver_api.dart';
import 'package:mailburrow/search_filters.dart';

import 'open_archiver_fault_checks.dart';

void main() {
  final contextPath = Platform.environment['MAILBURROW_OA_CONTEXT'];
  test(
    'Open Archiver fictional fixtures exercise the real adapter over HTTPS',
    () async {
      final contextFile = File(contextPath!);
      final context =
          jsonDecode(await contextFile.readAsString()) as Map<String, dynamic>;
      expect(context.keys.toSet(), {
        'server_version',
        'reader_token',
        'revoked_reader_token',
        'expired_reader_token',
        'own_source',
        'other_source',
        'own_message',
        'own_attachment',
        'own_attachment_bytes',
        'other_message',
        'other_attachment_path',
        'clockwork_message',
        'oldest_message',
        'own_messages',
        'server',
        'ca_file',
        'receipt',
      });
      final serverVersion = context['server_version'] as String;
      expect(serverVersion, anyOf('0.6.2', '0.7.0'));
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
      final own = context['own_source'] as String;
      final other = context['other_source'] as String;
      final untrusted = OpenArchiverApi(server, token);
      try {
        await expectLater(
          untrusted.accounts(),
          throwsA(isA<HandshakeException>()),
        );
      } finally {
        untrusted.close();
      }
      for (final key in [
        'fixture-invalid-reader',
        context['revoked_reader_token'] as String,
        context['expired_reader_token'] as String,
      ]) {
        final refused = OpenArchiverApi(server, key, trust: trust);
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
      final api = OpenArchiverApi(server, token, trust: trust);
      final downloads = Directory('${directory.path}/downloads');
      await downloads.create();
      try {
        final accounts = await api.accounts();
        expect(accounts.map((account) => account.id).toList(), [own]);
        final first = await api.emails(own, '', 1);
        final second = await api.emails(own, '', 2);
        expect(
          [first.totalItems, first.totalPages, first.page, second.page],
          [40, 2, 1, 2],
        );
        expect(first.totalIsEstimate, isFalse);
        expect([first.items.length, second.items.length], [25, 15]);
        final messages = [...first.items, ...second.items];
        expect(
          messages.map((m) => m.id).toSet(),
          (context['own_messages'] as List).toSet(),
        );
        final found = await api.emails(own, 'clockwork', 1);
        expect(found.totalIsEstimate, isTrue);
        expect(found.totalItems, 1);
        expect(found.items.single.id, context['clockwork_message']);
        final body = await api.message(found.items.single.id);
        expect(
          '${body.textBody} ${body.htmlBody}'.toLowerCase(),
          contains('clockwork'),
        );
        final oldest = await api.emails(
          own,
          '',
          1,
          filters: const SearchFilters(sortOrder: 'asc'),
        );
        expect(oldest.items.first.id, context['oldest_message']);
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
          dated.items.every((m) => m.sentDate!.startsWith('2026-10-28')),
          isTrue,
        );
        final sample = await api.message(context['own_message'] as String);
        final attachmentId = context['own_attachment'] as String;
        final attachment = sample.attachments.singleWhere(
          (a) => a.id == attachmentId,
        );
        final destination = File('${downloads.path}/attachment.bin');
        await api.downloadAttachment(
          context['own_message'] as String,
          attachmentId,
          destination,
        );
        expect(await destination.length(), attachment.size);
        expect(
          base64Encode(await destination.readAsBytes()),
          context['own_attachment_bytes'],
        );
        await destination.delete();

        // These targets have succeeded with the other reader before Dart starts.
        final foreignBrowse = await api.emails(other, '', 1);
        expect(foreignBrowse.totalItems, 0);
        expect(foreignBrowse.items, isEmpty);
        final foreignSearch = await api.emails(other, 'wholesale', 1);
        expect(foreignSearch.totalItems, 0);
        expect(foreignSearch.items, isEmpty);
        final leak = await api.emails(own, 'wholesale', 1);
        expect(leak.items, isEmpty);
        for (final read in [
          () => api.get('archived-emails/${context['other_message']}'),
          () => api.get('storage/download', {
            'path': context['other_attachment_path'] as String,
          }),
        ]) {
          await expectLater(
            read(),
            throwsA(
              isA<ArchiveFailure>().having((e) => e.status, 'status', 404),
            ),
          );
        }
        await expectLater(api.folders(own), throwsA(isA<UnsupportedError>()));
        await expectLater(api.stats(), throwsA(isA<UnsupportedError>()));
        await checkOpenArchiverTransportFaults(
          server: server,
          trust: trust,
          own: own,
          messageId: context['own_message'] as String,
          attachmentId: attachmentId,
          attachmentSize: attachment.size,
          directory: downloads,
        );
        await receipt.writeAsString(
          jsonEncode({
            'schema_version': 3,
            'expired_reader_refused': true,
            'fault_checks': openArchiverFaultChecks,
            'server_version': serverVersion,
            'checks': [
              'sources',
              'browse',
              'paging',
              'search',
              'date_and_sort',
              'message',
              'attachment',
              'authentication',
              'source_isolation',
              'tls_verification',
              'capability_refusals',
            ],
          }),
        );
      } finally {
        api.close();
        await downloads.delete(recursive: true);
      }
    },
    skip: contextPath == null
        ? 'Run through tools/compatibility/open_archiver_recipe.py --run.'
        : false,
    timeout: const Timeout(Duration(minutes: 3)),
  );
}
