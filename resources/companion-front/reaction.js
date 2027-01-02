// Stateless projection of CompanionReaction v1. No local relationship updates.
function projectReaction(state) {
  const feelings = { happiness:2, excitement:2, affection:1, embarrassment:3,
    anger:6, jealousy:6, frustration:6, anxiety:7, fear:7, sadness:7,
    loneliness:7, stress:7, boredom:9, curiosity:5 };
  const trust = state?.relationship?.effective?.trust ?? 0;
  const mood = state?.mood ?? 0;
  const positive = state?.emotion === 'happiness' || state?.emotion === 'affection';
  const level = state?.strength ?? .65;
  const strength = Math.max(0, Math.min(1, level + (positive ? mood * .1 : 0)));
  return {
    feeling: feelings[state?.emotion] ?? (mood > .2 ? 1 : mood < -.2 ? 7 : 0),
    strength,
    pause: Math.max(0, Math.min(.4, .2 - trust * .1 - mood * .07 - strength * .08)),
  };
}
