import { DemoExperience } from '../../components/demo-experience';

export const metadata = {
  title: 'Démonstration guidée — PFA-Dialyse',
  description:
    'Parcours interactif de démonstration : télémétrie MQTT, alerte critique, OCR, historique et contrôle des rôles.',
};

export default function DemoPage() {
  return <DemoExperience />;
}
