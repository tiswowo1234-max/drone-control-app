// docs/api.md v0.11 앱 기능 시험: mode 4 태그 옆 고정 사진(16장) — config.tag_photo, 설정, '사진 확인' 버튼,
// 지도 사진 자리, 사건 crop_source
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:drone_control/config.dart';
import 'package:drone_control/drone_client.dart';
import 'package:drone_control/main.dart';
import 'package:drone_control/protocol.dart';

import 'v010_test.dart' show configV010, stateV010;
import 'v09_test.dart' show borderIncident, detectionJson, updateMsg;
import 'widget_test.dart' show FakeLink;

const tagPhotoJson = {
  'anchor_tag_id': 6,
  'center_cm': {'x_cm': 100.0, 'y_cm': 120.0},
  'axis_deg': -32.0,
  'corners_cm': [
    [90.0, 135.0],
    [104.0, 140.0],
    [110.0, 105.0],
    [96.0, 100.0],
  ],
};

/// v0.11 서버 config: 모드 4개 + 사진 자리
Map<String, dynamic> configV011({Object? tagPhoto = tagPhotoJson}) => {
      ...configV010(),
      'api_version': '0.11',
      'incident_modes': ['border', 'slot', 'tag', 'tag_photo'],
      'tag_photo': tagPhoto,
    };

/// mode 4 사건 (3.5 형식 + crop_source)
Map<String, dynamic> tagPhotoIncident({
  String id = 'inc-9',
  double ts = 1763000900.5,
  String? cropSource = 'border',
  String status = 'pending',
  Map<String, dynamic>? detection,
}) =>
    {
      ...borderIncident(id: id, ts: ts, status: status, detection: detection),
      'method': 'tag_photo',
      'crop_source': cropSource,
    };

void main() {
  group('v0.11 메시지 파싱', () {
    test('config.tag_photo: 번호·중심·방향·네 모서리', () {
      final c = (ServerMessage.parse(jsonEncode(configV011())) as ConfigMsg).config;
      expect(c.incidentModes, ['border', 'slot', 'tag', 'tag_photo']);
      final p = c.tagPhoto!;
      expect(p.anchorTagId, 6);
      expect(p.center, const Offset(100, 120));
      expect(p.axisDeg, -32.0);
      expect(p.corners, hasLength(4));
      expect(p.corners.first, const Offset(90, 135));
    });

    test('config.tag_photo: null·이전 서버·형식 오류면 null', () {
      expect(AppConfig.fromJson(configV011(tagPhoto: null)).tagPhoto, isNull);
      expect(AppConfig.fromJson(configV010()).tagPhoto, isNull);
      expect(AppConfig.fallback.tagPhoto, isNull);
      expect(TagPhoto.fromJson({'anchor_tag_id': 6}), isNull); // 중심 없음
      expect(TagPhoto.fromJson({'center_cm': {'x_cm': 1, 'y_cm': 2}}), isNull); // 번호 없음
      final noCorners = TagPhoto.fromJson({
        'anchor_tag_id': 6,
        'center_cm': {'x_cm': 1, 'y_cm': 2},
        'corners_cm': ['x', [1], [3, 4]],
      })!;
      expect(noCorners.corners, [const Offset(3, 4)]);
      expect(noCorners.axisDeg, isNull);
    });

    test('incident: method tag_photo, crop_source, 한국어', () {
      final i = (ServerMessage.parse(jsonEncode({'type': 'incident', 'incident': tagPhotoIncident()}))
              as IncidentMsg)
          .incident;
      expect(i.method, 'tag_photo');
      expect(i.cropSource, 'border');
      expect(i.isTagAlert, isFalse);
      expect(i.detectionPending, isTrue);
      expect(i.placeText, '태그 옆 사진');
      expect(Incident.fromJson(tagPhotoIncident(cropSource: 'tag'))!.cropSource, 'tag');
      expect(Incident.fromJson(borderIncident())!.cropSource, isNull);
      expect(incidentMethodKo('tag_photo'), '태그 옆 고정 사진');
      expect(cropSourceKo('border'), '검은 테두리');
      expect(cropSourceKo('tag'), '태그 기준 (테두리 못 찾음)');
      expect(cropSourceKo(null), '모름');
      expect(incidentModeTitle('tag_photo'), 'mode 4 · 태그 옆 고정 사진 (AI 판별)');
      expect(incidentModeShort('tag_photo'), 'mode 4 태그 옆 사진');
      expect(incidentModeHelp('tag_photo', anchorTagId: 6), contains('6번 태그 옆 사진'));
      expect(incidentModeHelp('tag_photo'), contains('기준 태그 옆 사진'));
    });

    test('canPhotoCheck: 이륙·착륙·비상정지·사진 확인 중·드론 끊김이면 false', () {
      bool can(String mode, {bool connected = true}) =>
          DroneState.fromJson({...stateV010(mode: mode), 'connected': connected}).canPhotoCheck;
      for (final m in ['idle', 'hovering', 'moving', 'returning', 'following']) {
        expect(can(m), isTrue, reason: m);
      }
      for (final m in ['inspecting', 'taking_off', 'landing', 'emergency']) {
        expect(can(m), isFalse, reason: m);
      }
      expect(can('hovering', connected: false), isFalse);
    });
  });

  group('DroneClient 사진 확인', () {
    test('photoCheck → cmd photo_check, 오류 ack 전달', () async {
      final link = FakeLink();
      final client = DroneClient(connector: (_) async => link)..connect(Uri.parse('ws://t:8000/ws'));
      await Future<void>.delayed(Duration.zero);
      final f = client.photoCheck();
      final cmd = link.cmds.single;
      expect(cmd['cmd'], 'photo_check');
      expect(cmd.keys.toSet(), {'type', 'id', 'cmd'});
      link.push({'type': 'ack', 'id': cmd['id'], 'ok': false, 'error': 'BAD_REQUEST', 'message': '설정에서 mode 4를 고르세요'});
      final r = await f;
      expect(r.ok, isFalse);
      expect(r.error, 'BAD_REQUEST');
      expect(r.message, '설정에서 mode 4를 고르세요');
      client.dispose();
    });

    test('PHOTO_CHECK_START·PHOTO_CHECK_TAG_ONLY event는 다른 알림처럼 화면에 전달된다', () async {
      final link = FakeLink();
      final client = DroneClient(connector: (_) async => link)..connect(Uri.parse('ws://t:8000/ws'));
      await Future<void>.delayed(Duration.zero);
      final events = <DroneEvent>[];
      client.events.listen(events.add);
      link.push({'type': 'event', 'level': 'info', 'code': 'PHOTO_CHECK_START', 'message': '6번 태그 옆 사진 확인 시작'});
      link.push({'type': 'event', 'level': 'info', 'code': 'PHOTO_CHECK_TAG_ONLY', 'message': '테두리를 못 찾아 태그 기준으로 맞춥니다'});
      await Future<void>.delayed(Duration.zero);
      expect(events.map((e) => e.code), ['PHOTO_CHECK_START', 'PHOTO_CHECK_TAG_ONLY']);
      client.dispose();
    });
  });

  group('v0.11 화면', () {
    late FakeLink link;
    late DroneClient client;

    Future<void> start(WidgetTester tester,
        {Map<String, dynamic>? config, Map<String, dynamic>? state}) async {
      tester.view.physicalSize = const Size(1080, 2340);
      tester.view.devicePixelRatio = 2.75; // 약 393 x 851
      addTearDown(tester.view.reset);
      link = FakeLink();
      client = DroneClient(connector: (_) async => link)..connect(Uri.parse('ws://test:8000/ws'));
      await tester.pumpWidget(DroneControlApp(client: client));
      await tester.pump();
      link.push(config ?? configV011());
      link.push(state ?? stateV010(incidentMode: 'tag_photo'));
      await tester.pump();
    }

    Future<void> finish(WidgetTester tester) async {
      await tester.pumpWidget(const SizedBox());
      client.dispose();
    }

    Future<void> settle(WidgetTester tester) async {
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
    }

    ListTile tile(WidgetTester tester, String m) =>
        tester.widget<ListTile>(find.byKey(Key('incident-mode-$m')));

    FilledButton photoButton(WidgetTester tester) =>
        tester.widget<FilledButton>(find.byKey(const Key('btn-photo-check')));

    testWidgets('설정: mode 4가 보이고 태그 번호 설명, 누르면 set_incident_mode tag_photo', (tester) async {
      await start(tester, state: stateV010(incidentMode: 'border'));
      await tester.tap(find.byKey(const Key('btn-settings')));
      await tester.pumpAndSettle();
      expect(find.text('mode 4 · 태그 옆 고정 사진 (AI 판별)'), findsOneWidget);
      expect(find.textContaining('6번 태그 옆 사진'), findsOneWidget);
      expect(tile(tester, 'tag_photo').onTap, isNotNull);
      await tester.tap(find.byKey(const Key('incident-mode-tag_photo')));
      await tester.pump();
      expect(link.cmds.last['cmd'], 'set_incident_mode');
      expect(link.cmds.last['mode'], 'tag_photo');
      link.push({'type': 'ack', 'id': link.cmds.last['id'], 'ok': true});
      await tester.pump();
      await finish(tester);
    });

    testWidgets('설정: config.tag_photo가 null이면 mode 4를 고를 수 없고 이유가 보인다', (tester) async {
      await start(tester,
          config: configV011(tagPhoto: null), state: stateV010(incidentMode: 'border'));
      await tester.tap(find.byKey(const Key('btn-settings')));
      await tester.pumpAndSettle();
      expect(tile(tester, 'tag_photo').onTap, isNull);
      expect(tile(tester, 'tag_photo').enabled, isFalse);
      expect(find.textContaining('사진 위치를 보내지 않아'), findsOneWidget);
      expect(tile(tester, 'tag').onTap, isNotNull); // 다른 모드는 그대로
      await finish(tester);
    });

    testWidgets('지도 mode 4: 사진 자리·사진 확인 버튼·상태 줄·출동 안내', (tester) async {
      await start(tester);
      expect(find.byKey(const Key('tag-photo-rect')), findsOneWidget);
      expect(find.byKey(const Key('tag-photo-label')), findsOneWidget);
      expect(find.byKey(const Key('slot-1')), findsNothing);
      expect(find.byKey(const Key('alert-tag-4')), findsNothing);
      expect(find.textContaining('mode 4 태그 옆 사진', findRichText: true), findsOneWidget);
      expect(find.byKey(const Key('btn-photo-check')), findsOneWidget);
      expect(photoButton(tester).onPressed, isNotNull);
      expect(find.byKey(const Key('photo-check-blocked')), findsNothing);

      await tester.tap(find.byKey(const Key('btn-dispatch')));
      await tester.pump();
      expect(find.textContaining('[사진 확인] 버튼으로 확인합니다'), findsOneWidget);
      await finish(tester);
    });

    testWidgets('지도: 다른 모드면 사진 자리도 사진 확인 버튼도 없다', (tester) async {
      for (final m in ['border', 'slot', 'tag']) {
        await start(tester, state: stateV010(incidentMode: m));
        expect(find.byKey(const Key('tag-photo-rect')), findsNothing, reason: m);
        expect(find.byKey(const Key('tag-photo-label')), findsNothing, reason: m);
        expect(find.byKey(const Key('btn-photo-check')), findsNothing, reason: m);
        await finish(tester);
      }
    });

    testWidgets('사진 확인 버튼 → photo_check, 성공 알림; 사진 확인 중이면 막힘', (tester) async {
      await start(tester);
      await tester.tap(find.byKey(const Key('btn-photo-check')));
      await tester.pump();
      expect(link.cmds.last['cmd'], 'photo_check');
      // 응답 기다리는 동안 다시 누를 수 없다
      expect(photoButton(tester).onPressed, isNull);
      link.push({'type': 'ack', 'id': link.cmds.last['id'], 'ok': true});
      await tester.pump();
      await tester.pump();
      expect(find.text('사진 확인 명령을 보냈습니다'), findsOneWidget);

      link.push({'type': 'event', 'level': 'info', 'code': 'PHOTO_CHECK_START', 'message': '6번 태그 옆 사진 확인 시작'});
      link.push(stateV010(mode: 'inspecting', incidentMode: 'tag_photo'));
      await tester.pump();
      expect(find.text('6번 태그 옆 사진 확인 시작'), findsOneWidget);
      expect(photoButton(tester).onPressed, isNull);
      expect(find.text('사진 확인 중'), findsOneWidget); // 버튼 이름
      expect(find.byKey(const Key('photo-check-blocked')), findsOneWidget);
      expect(find.textContaining('6번 태그 옆 사진으로 가서'), findsOneWidget); // 배너
      // 정지·착륙은 그대로 누를 수 있다
      expect(tester.widget<FilledButton>(find.byKey(const Key('btn-stop'))).onPressed, isNotNull);
      await finish(tester);
    });

    testWidgets('사진 확인 버튼: 이륙·착륙·비상정지·드론 끊김·서버 끊김이면 막힘', (tester) async {
      await start(tester, state: stateV010(mode: 'idle', incidentMode: 'tag_photo'));
      expect(photoButton(tester).onPressed, isNotNull); // 착지 상태 → 서버가 이륙부터
      for (final m in ['taking_off', 'landing', 'emergency']) {
        link.push(stateV010(mode: m, incidentMode: 'tag_photo'));
        await tester.pump();
        expect(photoButton(tester).onPressed, isNull, reason: m);
      }
      link.push({...stateV010(incidentMode: 'tag_photo'), 'connected': false});
      await tester.pump();
      expect(photoButton(tester).onPressed, isNull, reason: 'drone offline');
      link.push(stateV010(mode: 'moving', incidentMode: 'tag_photo'));
      await tester.pump();
      expect(photoButton(tester).onPressed, isNotNull, reason: 'moving → 서버가 출동 취소 후 시작');
      // 서버 연결이 끊김
      link.ctrl.close();
      await tester.pump();
      expect(photoButton(tester).onPressed, isNull, reason: 'server offline');
      await finish(tester);
    });

    testWidgets('사진 확인 거부: 서버 문장을 보여 준다', (tester) async {
      await start(tester);
      await tester.tap(find.byKey(const Key('btn-photo-check')));
      await tester.pump();
      link.push({
        'type': 'ack',
        'id': link.cmds.last['id'],
        'ok': false,
        'error': 'BAD_REQUEST',
        'message': '설정에서 mode 4를 고르세요',
      });
      await tester.pump();
      await tester.pump();
      expect(find.text('사진 확인 실패: 설정에서 mode 4를 고르세요'), findsOneWidget);

      await tester.tap(find.byKey(const Key('btn-photo-check')));
      await tester.pump();
      link.push({'type': 'ack', 'id': link.cmds.last['id'], 'ok': false, 'error': 'LOW_BATTERY'});
      await tester.pump();
      await tester.pump();
      expect(find.text('사진 확인 실패: 배터리가 부족해 출동할 수 없습니다'), findsOneWidget);
      await finish(tester);
    });

    testWidgets('mode 4 사건: AI 판별 칸 + 잘라낸 기준 (테두리 / 태그 기준)', (tester) async {
      await start(tester);
      link.push({'type': 'incident', 'incident': tagPhotoIncident()});
      await tester.pump();
      expect(find.byKey(const Key('incident-alert')), findsOneWidget);
      expect(find.textContaining('AI 판별 중'), findsOneWidget);
      await tester.tap(find.byKey(const Key('incident-alert')));
      await settle(tester);
      expect(find.byKey(const Key('detection-pending')), findsOneWidget);
      expect(find.text('태그 옆 고정 사진'), findsOneWidget); // 방식
      expect(find.byKey(const Key('incident-crop-source')), findsOneWidget);
      expect(find.text('검은 테두리'), findsOneWidget);

      // 판별 결과가 오면 mode 1과 같이 바뀐다. 태그 기준으로 잘랐다면 그렇게 보인다.
      link.push(updateMsg(tagPhotoIncident(cropSource: 'tag', status: 'done', detection: detectionJson)));
      await tester.pump();
      expect(find.byKey(const Key('detection')), findsOneWidget);
      expect(find.text('태그 기준 (테두리 못 찾음)'), findsOneWidget);
      expect(find.byKey(const Key('detection-alert')), findsOneWidget);
      await tester.pump(const Duration(seconds: 16));
      await finish(tester);
    });

    testWidgets('다른 방식 사건(crop_source 없음)에는 잘라낸 기준 줄이 없다', (tester) async {
      await start(tester);
      link.push({'type': 'incident', 'incident': borderIncident()});
      await tester.pump();
      await tester.tap(find.byKey(const Key('incident-alert')));
      await settle(tester);
      expect(find.byKey(const Key('incident-crop-source')), findsNothing);
      await finish(tester);
    });
  });
}
