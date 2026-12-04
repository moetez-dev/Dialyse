import 'package:flutter_test/flutter_test.dart';

import 'package:mobile/features/alerts_history/data/models/alert_history_model.dart';
import 'package:mobile/features/alerts_history/domain/entities/alert_guidance.dart';

void main() {
  group('AlertHistoryModel.fromJson — ai_guidance', () {
    test('parses the deterministic ai_guidance of a monitoring alert', () {
      final json = <String, dynamic>{
        'id': 'alert-1',
        'source': 'monitoring.Alerte',
        'alert_type': 'PA',
        'message': 'Pression artérielle trop basse',
        'danger_level': 'RED',
        'severity': 'RED',
        'status': 'NEW',
        'timestamp': '2026-08-11T09:31:00Z',
        'ai_guidance': {
          'status': 'ready',
          'source': 'Règle interne prédéfinie — non générée par IA; '
              'validation médicale requise',
          'cause':
              'Mesure de Pression artérielle : 55 mmHg, seuil déclencheur '
                  '< 70 mmHg (critique), gravité critique.',
          'recommendations': [
            'Vérifier la pression artérielle et l\'état du patient.',
            'Appliquer le protocole clinique local correspondant.',
          ],
          'urgent_escalation': true,
        },
      };

      final alert = AlertHistoryModel.fromJson(json);

      expect(alert.hasExplanation, isTrue);
      expect(alert.guidance.isReady, isTrue);
      expect(alert.guidance.urgentEscalation, isTrue);
      expect(alert.guidance.cause, contains('55 mmHg'));
      expect(alert.guidance.recommendations, hasLength(2));
      expect(alert.guidance.source, contains('non générée par IA'));
    });

    test('falls back to an empty guidance when ai_guidance is absent', () {
      final json = <String, dynamic>{
        'id': 'alert-2',
        'source': 'monitoring.Alerte',
        'alert_type': 'PA',
        'message': 'Alerte',
        'danger_level': 'HIGH',
        'status': 'ACK',
      };

      final alert = AlertHistoryModel.fromJson(json);

      expect(alert.guidance.status, 'unavailable');
      expect(alert.guidance.recommendations, isEmpty);
      expect(alert.hasExplanation, isFalse);
    });

    test('unavailable guidance never claims content', () {
      const guidance = AlertGuidance(
        status: 'unavailable',
        source: 'Règle interne non générée par IA',
        cause: '',
        recommendations: <String>[],
        urgentEscalation: true,
      );

      expect(guidance.hasContent, isFalse);
      expect(guidance.isReady, isFalse);
    });

    test('a seance alert (non-monitoring) is not shown as explanation even '
        'with content', () {
      final json = <String, dynamic>{
        'id': '7',
        'source': 'seances.Alert',
        'alert_type': 'Pression',
        'message': 'Alerte séance',
        'danger_level': 'HIGH',
        'status': 'NEW',
        'ai_guidance': {
          'status': 'ready',
          'source': 'règle',
          'cause': 'cause',
          'recommendations': <String>['action'],
          'urgent_escalation': false,
        },
      };

      final alert = AlertHistoryModel.fromJson(json);

      expect(alert.guidance.hasContent, isTrue);
      expect(alert.hasExplanation, isFalse); // non-monitoring source
    });
  });
}
