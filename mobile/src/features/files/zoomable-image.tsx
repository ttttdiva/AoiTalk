import React, { useEffect, useRef, type ReactNode } from "react";
import {
  Animated,
  Image,
  PanResponder,
  StyleSheet,
  View,
  type GestureResponderEvent,
} from "react-native";
import type { FilesMediaSource } from "../../lib/files-types";

type Size = { width: number; height: number };
type Point = { x: number; y: number };
type Pose = Point & { scale: number };
type Touch = GestureResponderEvent["nativeEvent"]["touches"][number];

const FIT: Pose = { x: 0, y: 0, scale: 1 };
const DOUBLE_TAP_DELAY = 260;
const clamp = (value: number, min: number, max: number) =>
  Math.min(max, Math.max(min, value));

function boundPose(pose: Pose, frame: Size, image: Size | null): Pose {
  if (!image || pose.scale <= 1.03) return FIT;
  const fit = Math.min(frame.width / image.width, frame.height / image.height);
  const x = Math.max(0, (image.width * fit * pose.scale - frame.width) / 2);
  const y = Math.max(0, (image.height * fit * pose.scale - frame.height) / 2);
  return { x: clamp(pose.x, -x, x), y: clamp(pose.y, -y, y), scale: pose.scale };
}

function point(touch: Touch): Point {
  return { x: touch.pageX, y: touch.pageY };
}

function pinch(first: Touch, second: Touch) {
  return {
    x: (first.pageX + second.pageX) / 2,
    y: (first.pageY + second.pageY) / 2,
    distance: Math.max(1, Math.hypot(first.pageX - second.pageX, first.pageY - second.pageY)),
    fingers: [first.identifier, second.identifier].sort().join(":"),
  };
}

type Gesture = {
  start: Point;
  origin: Point;
  moved: boolean;
  consumesSwipe: boolean;
  hadMultipleTouches: boolean;
  single: Touch["identifier"] | null;
  pinch: (ReturnType<typeof pinch> & { pose: Pose }) | null;
  pose: Pose;
};

type Props = {
  source: FilesMediaSource | null;
  direction: number;
  hasPrevious: boolean;
  hasNext: boolean;
  onLoad: () => void;
  onError: () => void;
  onSingleTap: () => void;
  onPage: (delta: number) => void;
  onClose: () => void;
  children?: ReactNode;
};

export function ZoomableImage(props: Props) {
  const latest = useRef(props);
  latest.current = props;
  const frame = useRef<Size>({ width: 1, height: 1 });
  const image = useRef<Size | null>(null);
  const pose = useRef(FIT);
  const gesture = useRef<Gesture | null>(null);
  const tap = useRef<{ at: number; point: Point; timer: ReturnType<typeof setTimeout> } | null>(null);
  const pageX = useRef(new Animated.Value(props.direction * 44)).current;
  const imageX = useRef(new Animated.Value(0)).current;
  const imageY = useRef(new Animated.Value(0)).current;
  const zoom = useRef(new Animated.Value(1)).current;

  function apply(next: Pose) {
    pose.current = boundPose(next, frame.current, image.current);
    imageX.setValue(pose.current.x);
    imageY.setValue(pose.current.y);
    zoom.setValue(pose.current.scale);
  }

  function settlePage() {
    Animated.timing(pageX, { toValue: 0, duration: 150, useNativeDriver: true }).start();
  }

  function cancelTap() {
    if (tap.current) clearTimeout(tap.current.timer);
    tap.current = null;
  }

  function zoomAt(start: Pose, scale: number, from: Point, to: Point, origin: Point) {
    const nextScale = clamp(scale, 1, 5);
    const ratio = nextScale / start.scale;
    const centerX = origin.x + frame.current.width / 2;
    const centerY = origin.y + frame.current.height / 2;
    apply({
      scale: nextScale,
      x: to.x - centerX - (from.x - centerX - start.x) * ratio,
      y: to.y - centerY - (from.y - centerY - start.y) * ratio,
    });
  }

  const responder = useRef<ReturnType<typeof PanResponder.create> | null>(null);
  if (!responder.current) {
    responder.current = PanResponder.create({
      onStartShouldSetPanResponder: () => true,
      onPanResponderGrant: ({ nativeEvent }) => {
        const start = point(nativeEvent);
        gesture.current = {
          start,
          origin: { x: start.x - nativeEvent.locationX, y: start.y - nativeEvent.locationY },
          moved: false,
          consumesSwipe: pose.current.scale > 1,
          hadMultipleTouches: false,
          single: nativeEvent.identifier,
          pinch: null,
          pose: pose.current,
        };
      },
      onPanResponderStart: ({ nativeEvent }) => {
        if (!gesture.current || nativeEvent.touches.length < 2) return;
        gesture.current.consumesSwipe = true;
        gesture.current.hadMultipleTouches = true;
        gesture.current.single = null;
        gesture.current.pinch = null;
        cancelTap();
        pageX.setValue(0);
      },
      onPanResponderMove: ({ nativeEvent }) => {
        const active = gesture.current;
        const [first, second] = nativeEvent.touches;
        if (!active || !first) return;

        if (second) {
          active.consumesSwipe = true;
          active.hadMultipleTouches = true;
          active.single = null;
          const current = pinch(first, second);
          if (active.pinch?.fingers !== current.fingers) {
            active.pinch = { ...current, pose: pose.current };
          }
          const baseline = active.pinch;
          zoomAt(baseline.pose, baseline.pose.scale * current.distance / baseline.distance,
            baseline, current, active.origin);
          return;
        }

        if (active.single !== first.identifier) {
          active.single = first.identifier;
          active.pinch = null;
          active.start = point(first);
          active.pose = pose.current;
        }
        const dx = first.pageX - active.start.x;
        const dy = first.pageY - active.start.y;
        if (Math.hypot(dx, dy) > 8) {
          active.moved = true;
          cancelTap();
        }
        if (active.consumesSwipe) {
          apply({ ...active.pose, x: active.pose.x + dx, y: active.pose.y + dy });
        } else if (Math.abs(dx) > 10 && Math.abs(dx) > Math.abs(dy) * 1.3) {
          const hasNeighbor = dx < 0 ? latest.current.hasNext : latest.current.hasPrevious;
          const limit = frame.current.width * (hasNeighbor ? 0.35 : 0.08);
          pageX.setValue(clamp(dx * (hasNeighbor ? 0.75 : 0.2), -limit, limit));
        } else {
          pageX.setValue(0);
        }
      },
      onPanResponderRelease: ({ nativeEvent }) => {
        const active = gesture.current;
        gesture.current = null;
        settlePage();
        if (!active || active.hadMultipleTouches || nativeEvent.identifier !== active.single) return;
        const x = nativeEvent.pageX - active.start.x;
        const y = nativeEvent.pageY - active.start.y;
        if (!active.consumesSwipe) {
          if (Math.abs(x) > 50 && Math.abs(x) > Math.abs(y) * 1.3) {
            if (x < 0 && latest.current.hasNext) latest.current.onPage(1);
            if (x > 0 && latest.current.hasPrevious) latest.current.onPage(-1);
            return;
          }
          if (y > 80 && y > Math.abs(x) * 1.3) {
            latest.current.onClose();
            return;
          }
        }
        if (active.moved || Math.hypot(x, y) > 8) {
          cancelTap();
          return;
        }
        // A second tap zooms around the tap position. A pan or pinch always
        // cancels the delayed single-tap action.
        const now = Date.now();
        const end = point(nativeEvent);
        if (tap.current && now - tap.current.at <= DOUBLE_TAP_DELAY &&
            Math.hypot(tap.current.point.x - end.x, tap.current.point.y - end.y) < 36) {
          cancelTap();
          if (pose.current.scale > 1) apply(FIT);
          else zoomAt(FIT, 2.5, end, end, active.origin);
          return;
        }
        cancelTap();
        tap.current = {
          at: now,
          point: end,
          timer: setTimeout(() => {
            tap.current = null;
            latest.current.onSingleTap();
          }, DOUBLE_TAP_DELAY),
        };
      },
      onPanResponderTerminate: () => {
        gesture.current = null;
        cancelTap();
        settlePage();
      },
      onPanResponderTerminationRequest: () => false,
    });
  }

  useEffect(() => {
    const entryAnimation = Animated.timing(pageX, { toValue: 0, duration: 150, useNativeDriver: true });
    entryAnimation.start();
    return () => {
      entryAnimation.stop();
      cancelTap();
    };
  }, [pageX]);

  return (
    <View
      testID="zoomable-image-surface"
      style={styles.stage}
      {...responder.current.panHandlers}
      onLayout={({ nativeEvent: { layout } }) => {
        if (frame.current.width === layout.width && frame.current.height === layout.height) return;
        const firstLayout = frame.current.width === 1;
        frame.current = layout;
        if (firstLayout) return;
        gesture.current = null;
        apply(FIT);
        pageX.setValue(0);
      }}
    >
      <Animated.View pointerEvents="none" style={[StyleSheet.absoluteFill, { transform: [{ translateX: pageX }] }]}>
        {props.source ? (
          <Animated.View style={[StyleSheet.absoluteFill, {
            transform: [{ translateX: imageX }, { translateY: imageY }, { scale: zoom }],
          }]}>
            <Image
              testID="zoomable-image"
              source={props.source}
              style={styles.image}
              resizeMode="contain"
              onLoad={({ nativeEvent: { source } }) => {
                image.current = source.width && source.height ? source : null;
                props.onLoad();
              }}
              onError={props.onError}
            />
          </Animated.View>
        ) : null}
      </Animated.View>
      {props.children}
    </View>
  );
}

const styles = StyleSheet.create({
  stage: { flex: 1, overflow: "hidden" },
  image: { width: "100%", height: "100%" },
});
