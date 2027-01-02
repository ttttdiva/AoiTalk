export {
  fetchOnboardingGuideState,
  patchOnboardingGuideState,
} from "./api";
export {
  OnboardingGuideOverlay,
  type OnboardingGuideOverlayProps,
} from "./onboarding-guide-overlay";
export {
  computeBackdropSegments,
  computeGuideCardPosition,
  computeSpotlightRect,
  isPointInsideRect,
  rectsOverlap,
  type BackdropSegment,
  type CardPosition,
  type RectBox,
  type SafeAreaBounds,
  type ViewportSize,
} from "./positioning";
export {
  MOBILE_ONBOARDING_GUIDE_STEPS,
  resolveFallbackTargetRect,
} from "./steps";
export {
  measureOnboardingGuideTarget,
  notifyOnboardingGuideTargetLayout,
  registerOnboardingGuideTarget,
  resetOnboardingGuideTargets,
  subscribeOnboardingGuideTargets,
  useOnboardingGuideTarget,
  type TargetMeasureFn,
} from "./target-registry";
export {
  clampGuideStep,
  defaultOnboardingGuideState,
  extractOnboardingGuideStateFromResponse,
  MAX_ONBOARDING_GUIDE_STEP,
  normalizeOnboardingGuideState,
  ONBOARDING_GUIDE_KEY,
  ONBOARDING_GUIDE_VERSION,
  resolveInitialGuideStep,
  shouldShowOnboardingGuide,
  type OnboardingGuidePatch,
  type OnboardingGuidePlacement,
  type OnboardingGuideState,
  type OnboardingGuideStep,
  type OnboardingGuideTargetId,
} from "./types";
export {
  useMobileOnboardingGuide,
  type OnboardingGuideLoadStatus,
  type UseMobileOnboardingGuideOptions,
  type UseMobileOnboardingGuideResult,
} from "./use-mobile-onboarding-guide";
