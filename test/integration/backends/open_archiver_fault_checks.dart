// Fixed faults are injected by the disposable HTTPS bridge, never by app code.
import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:mailburrow/archive_api.dart';
import 'package:mailburrow/open_archiver_api.dart';
import 'package:mailburrow/archive_trust.dart';
import 'package:mailburrow/attachment_download.dart';
import 'package:mailburrow/message_load.dart';

const openArchiverFaultChecks = [
  'malformed_json',
  'malformed_shape',
  'invalid_utf8',
  'oversized_declared',
  'oversized_chunked',
  'truncated_response',
  'response_timeout',
  'search_cancellation',
  'message_cancellation',
  'attachment_truncation',
  'attachment_limit',
  'attachment_stream_limit',
  'attachment_timeout',
  'attachment_cancellation',
];

// Observe the first real response chunk without replacing the HTTP client,
// decoder, cancellation controller or any production transport behavior.
class _ObservedOpenArchiver extends OpenArchiverApi {
  _ObservedOpenArchiver(
    super.server,
    super.key, {
    super.trust,
    super.responseTimeout,
    super.attachmentByteLimit,
    super.attachmentIdleTimeout,
  });

  var firstChunk = Completer<void>();

  @override
  Future<T> send<T>(
    String path,
    Map<String, String>? query,
    Future<T> Function(Stream<List<int>> body, int contentLength) read, {
    Duration? timeout,
    List<int>? requestBody,
  }) => super.send(
    path,
    query,
    (body, length) => read(
      body.map((chunk) {
        if (!firstChunk.isCompleted) firstChunk.complete();
        return chunk;
      }),
      length,
    ),
    timeout: timeout,
    requestBody: requestBody,
  );
}

Future<void> checkOpenArchiverTransportFaults({
  required Uri server,
  required ArchiveTrust trust,
  required String own,
  required String messageId,
  required String attachmentId,
  required int attachmentSize,
  required Directory directory,
}) async {
  expect(attachmentSize, greaterThan(2));
  final completed = <String>[];
  for (final scenario in openArchiverFaultChecks) {
    final api = _ObservedOpenArchiver(
      server,
      'fixture-fault-$scenario',
      trust: trust,
      responseTimeout: scenario == 'response_timeout'
          ? const Duration(milliseconds: 500)
          : const Duration(seconds: 5),
      attachmentByteLimit: attachmentSize,
      attachmentIdleTimeout: scenario == 'attachment_timeout'
          ? const Duration(milliseconds: 500)
          : const Duration(seconds: 5),
    );
    final destination = File('${directory.path}/fault-$scenario.bin');
    try {
      if (scenario.startsWith('attachment_') ||
          scenario == 'message_cancellation') {
        await api.accounts();
        final listed = await api.emails(own, '', 1);
        expect(listed.items.any((item) => item.id == messageId), isTrue);
        api.firstChunk = Completer<void>();
      }
      if (scenario.startsWith('attachment_')) {
        // Establish the handle and exact expected size through real server reads.
        final message = await api.message(messageId);
        expect(
          message.attachments.any(
            (file) => file.id == attachmentId && file.size == attachmentSize,
          ),
          isTrue,
        );
        final transfer = AttachmentDownload();
        var progress = 0;
        final failure = switch (scenario) {
          'attachment_limit' ||
          'attachment_stream_limit' => isA<AttachmentTooLarge>(),
          'attachment_timeout' => isA<TimeoutException>(),
          'attachment_cancellation' => isA<AttachmentDownloadCancelled>(),
          _ => anyOf(isA<HttpException>(), isA<FormatException>()),
        };
        await expectLater(
          api.downloadAttachment(
            messageId,
            attachmentId,
            destination,
            transfer: transfer,
            onProgress: (received) {
              progress = received;
              if (scenario == 'attachment_cancellation') transfer.cancel();
            },
          ),
          throwsA(failure),
          reason: scenario,
        );
        if (scenario == 'attachment_timeout' ||
            scenario == 'attachment_cancellation') {
          expect(progress, greaterThan(0), reason: 'stream must have started');
        }
        expect(await destination.exists(), isFalse, reason: scenario);
      } else if (scenario == 'search_cancellation') {
        final checking = expectLater(
          api.emails(own, 'clockwork', 1),
          throwsA(isA<HttpException>()),
        );
        await api.firstChunk.future.timeout(const Duration(seconds: 3));
        api.cancelEmailRequests();
        await checking;
      } else if (scenario == 'message_cancellation') {
        final load = MessageLoad();
        final checking = expectLater(
          api.messageWithCancellation(messageId, load),
          throwsA(isA<MessageLoadCancelled>()),
        );
        await api.firstChunk.future.timeout(const Duration(seconds: 3));
        load.cancel();
        await checking;
      } else {
        final failure = switch (scenario) {
          'oversized_declared' ||
          'oversized_chunked' => isA<ArchiveResponseTooLarge>(),
          'truncated_response' => isA<HttpException>(),
          'response_timeout' => isA<TimeoutException>(),
          _ => isA<FormatException>(),
        };
        final checking = expectLater(
          api.accounts(),
          throwsA(failure),
          reason: scenario,
        );
        if (scenario == 'response_timeout') {
          await api.firstChunk.future.timeout(const Duration(seconds: 3));
        }
        await checking;
      }
      // A refused/cancelled request must leave unrelated reads usable. The
      // bridge forwards these with the actual restricted reader, never admin.
      if (scenario.startsWith('attachment_') ||
          scenario == 'search_cancellation' ||
          scenario == 'message_cancellation') {
        await expectLater(
          api.accounts().then(
            (accounts) => accounts.map((account) => account.id),
          ),
          completion([own]),
          reason: scenario,
        );
      } else {
        await expectLater(
          api.emails(own, '', 1).then((page) => page.totalItems),
          completion(40),
          reason: scenario,
        );
      }
      completed.add(scenario);
    } finally {
      api.close();
    }
  }
  expect(completed, openArchiverFaultChecks);
}
