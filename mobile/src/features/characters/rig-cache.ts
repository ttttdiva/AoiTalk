import * as FileSystem from 'expo-file-system/legacy';
import {RigNotCachedError} from './rig-errors';

/** Offline fallback: a missing or unreadable device copy is "not saved yet", not a failure. */
export async function readCachedJson<T>(path:string):Promise<T>{
 let text:string;
 try{text=await FileSystem.readAsStringAsync(path);}catch{throw new RigNotCachedError();}
 try{return JSON.parse(text) as T;}catch{throw new RigNotCachedError();}
}
